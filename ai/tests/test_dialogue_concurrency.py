import asyncio
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import dialogue, health
from app.core.config import settings
from app.services.dialogue import chat_service, embedder, vector_store


def make_app():
    app = FastAPI()
    api = APIRouter()
    api.include_router(health.router)
    api.include_router(dialogue.router)
    app.include_router(api, prefix="/api/v1")
    return app


@pytest.fixture
def model_calls(monkeypatch, tmp_path):
    calls = []

    class Model:
        def __init__(self, name):
            calls.append(name)

        def encode(self, texts, **kwargs):
            calls.append(texts)
            return np.ones((len(texts), 2), dtype="float32")

    monkeypatch.setattr(embedder, "_model", None)
    monkeypatch.setattr(vector_store, "VECTOR_STORE_BASE", tmp_path)
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=Model))
    return calls


@pytest.mark.parametrize("enabled", [False, True])
def test_startup_is_optional_and_never_writes_sessions(enabled, model_calls, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "dialogue_embedding_warmup", enabled)
    with TestClient(make_app()) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert len(model_calls) == (2 if enabled else 0)
        assert not list(tmp_path.iterdir())
        embedder.embed_text("첫 질문")
        assert model_calls.count(embedder.MODEL_NAME) == 1
        assert model_calls[-1] == ["첫 질문"]


def test_failed_preload_allows_lazy_retry(model_calls, monkeypatch):
    monkeypatch.setattr(settings, "dialogue_embedding_warmup", True)
    module = sys.modules["sentence_transformers"]
    real_constructor = module.SentenceTransformer

    def fail_once(name):
        module.SentenceTransformer = real_constructor
        raise OSError("model unavailable")

    module.SentenceTransformer = fail_once
    with TestClient(make_app()) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert embedder._model is None
        assert embedder.embed_text("재시도").shape == (2,)
        assert model_calls == [embedder.MODEL_NAME, ["재시도"]]


def test_concurrent_first_use_shares_model(model_calls):
    barrier = threading.Barrier(4, timeout=10)

    def request(_):
        barrier.wait()
        return embedder._get_model()

    with ThreadPoolExecutor(max_workers=4) as workers:
        models = list(workers.map(request, range(4)))
    assert model_calls == [embedder.MODEL_NAME]
    assert all(model is models[0] for model in models)


def test_search_during_snapshot_replacement_sees_complete_sessions(model_calls, monkeypatch):
    store = vector_store.DialogueVectorStore()
    store.add_session(7, 41, "YEONGCHEOL", [{"choice_text": "산책"}])
    ready, release = threading.Event(), threading.Event()
    replace = vector_store.os.replace

    def pause_before_replace(source, target):
        ready.set()
        assert release.wait(10)
        replace(source, target)

    monkeypatch.setattr(vector_store.os, "replace", pause_before_replace)
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(store.add_session, 7, 42, "YEONGCHEOL", [{"choice_text": "피아노"}])
        try:
            assert ready.wait(5)
            assert [r["session_id"] for r in store.search(7, "산책")] == [41]
        finally:
            release.set()
        pending.result()
    assert {r["session_id"] for r in store.search(7, "산책")} == {41, 42}
    assert store.search(8, "산책") == []


@pytest.fixture
def mock_claude(monkeypatch):
    prompts = []

    def respond(request):
        prompts.append(json.loads(request.content)["system"])
        return httpx.Response(200, json={"content": [{"type": "text", "text": "안녕"}]})

    local = partial(httpx.AsyncClient, transport=httpx.MockTransport(respond), trust_env=False)
    monkeypatch.setattr(chat_service, "httpx", SimpleNamespace(AsyncClient=local))
    monkeypatch.setattr(chat_service, "GMS_API_KEY", "")
    monkeypatch.setattr(chat_service, "GMS_BASE_URL", "https://wish.invalid/v1")
    return prompts


def test_chat_yields_to_event_loop_and_limits_searches(monkeypatch, mock_claude):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_search(pid, message):
        calls.append(threading.get_ident())
        started.set()
        assert release.wait(10)
        return [{"user_input": "산책", "npc_name": "YEONGCHEOL", "score": 0.9}]

    monkeypatch.setattr(chat_service, "_search_memories", slow_search)

    async def run():
        tasks = [asyncio.create_task(chat_service.generate_response(pid, "오늘", [])) for pid in (1, 2)]
        try:
            assert await asyncio.to_thread(started.wait, 5)
            # 첫 검색을 멈춘 상태에서도 이벤트 루프가 다음 작업을 실행해야 한다.
            assert len(calls) == 1 and calls[0] != threading.get_ident()
            assert chat_service._memory_search_limit.borrowed_tokens == 1
        finally:
            release.set()
        assert await asyncio.gather(*tasks) == [("안녕", False)] * 2

    asyncio.run(run())
    assert len(mock_claude) == 2 and all("산책" in p for p in mock_claude)


def test_failed_search_keeps_chat_available(monkeypatch, mock_claude):
    def fail(**kwargs):
        raise OSError("unreadable snapshot")

    monkeypatch.setattr(chat_service.dialogue_vector_store, "search", fail)
    assert asyncio.run(chat_service.generate_response(1, "오늘", [])) == ("안녕", False)
    assert mock_claude == [chat_service.SYSTEM_PROMPT]
