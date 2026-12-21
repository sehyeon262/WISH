"""자유 대화 API에서 과거 기억 검색 장애와 외부 AI 장애를 구분한다."""

import asyncio
import logging
import threading
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import dialogue
from app.core.config import settings
from app.services.dialogue import chat_service


ENDPOINT = "/api/v1/dialogue/chat"
BASE_URL = "https://wish.invalid/v1"
TEST_KEY = "synthetic-key-for-test"
MEMORY = "가상기억-공원산책"
HISTORY = [{"role": "user", "content": "가상이력-안녕"}, {"role": "assistant", "content": "반가워"}]
QUESTION = "가상질문-오늘은뭐해"
CHAT = {"patient_profile_id": 75431689, "user_message": QUESTION, "conversation_history": HISTORY}
PRIVATE_DETAIL = f"{TEST_KEY} {QUESTION} {MEMORY}"


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(settings, "dialogue_embedding_warmup", False)
    monkeypatch.setattr(chat_service, "GMS_API_KEY", TEST_KEY)
    monkeypatch.setattr(chat_service, "GMS_BASE_URL", BASE_URL)
    monkeypatch.setattr(
        chat_service.dialogue_vector_store,
        "search",
        lambda **kwargs: [{"user_input": MEMORY, "npc_name": "YEONGCHEOL", "score": 0.9}],
    )
    # 비동기 외부 POST만 대체한다. FastAPI 요청, 응답 검증과 lifespan은 그대로 실행한다.
    post = AsyncMock(return_value=httpx.Response(
        200, json={"content": [{"type": "text", "text": "  좋은 아침!  "}]},
        request=httpx.Request("POST", f"{BASE_URL}/messages"),
    ))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return post


@pytest.fixture
def client(provider):
    app = FastAPI()
    app.include_router(dialogue.router, prefix="/api/v1")
    with TestClient(app) as api:
        yield api


@pytest.mark.parametrize("search_fails", [False, True], ids=["memory", "memory-unavailable"])
def test_chat_preserves_current_question_and_history(client, provider, monkeypatch, search_fails):
    if search_fails:
        def fail(**kwargs):
            raise OSError("snapshot unavailable")

        monkeypatch.setattr(chat_service.dialogue_vector_store, "search", fail)

    response = client.post(ENDPOINT, json=CHAT)
    assert response.status_code == 200
    assert response.json() == {"npc_message": "좋은 아침!", "is_fallback": False}
    provider.assert_awaited_once()
    body = provider.await_args.kwargs["json"]
    assert body["messages"] == [*HISTORY, {"role": "user", "content": QUESTION}]
    if search_fails:
        assert body["system"] == chat_service.SYSTEM_PROMPT
    else:
        assert MEMORY in body["system"]


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout("timeout"),
    httpx.ConnectError("connection refused"),
    httpx.Response(429, text=PRIVATE_DETAIL, headers={"Retry-After": "60"}),
    httpx.Response(500, text=PRIVATE_DETAIL),
    httpx.Response(503, text=PRIVATE_DETAIL),
    httpx.Response(200, content=b"{"),
    httpx.Response(200, json=[]),
    httpx.Response(200, json={"content": []}),
    httpx.Response(200, json={"content": [{"type": "tool_use", "text": PRIVATE_DETAIL}]}),
    httpx.Response(200, json={"content": [{"type": "text", "text": None}]}),
    httpx.Response(200, json={"content": [{"type": "text", "text": 42}]}),
    httpx.Response(200, json={"content": [{"type": "text", "text": "   "}]}),
], ids=[
    "timeout", "connect", "429", "500", "503", "invalid-json", "invalid-root",
    "empty", "non-text", "null", "number", "whitespace",
])
def test_provider_failure_returns_one_fallback(client, provider, failure, caplog):
    if isinstance(failure, httpx.Response):
        failure.request = httpx.Request("POST", f"{BASE_URL}/messages")
        provider.return_value = failure
    else:
        provider.side_effect = failure

    response = client.post(ENDPOINT, json=CHAT)
    assert response.status_code == 200
    assert response.json() == {"npc_message": chat_service.FALLBACK_RESPONSE, "is_fallback": True}
    provider.assert_awaited_once()
    assert PRIVATE_DETAIL not in caplog.text


@pytest.mark.parametrize("source", ["search", "provider"])
def test_exception_details_never_enter_logs(client, provider, monkeypatch, caplog, source):
    caplog.set_level(logging.INFO, logger=chat_service.__name__)
    if source == "search":
        def fail(**kwargs):
            raise OSError(PRIVATE_DETAIL)

        monkeypatch.setattr(chat_service.dialogue_vector_store, "search", fail)
    else:
        provider.side_effect = httpx.ConnectError(PRIVATE_DETAIL)

    response = client.post(ENDPOINT, json=CHAT)
    assert response.status_code == 200
    assert response.json()["is_fallback"] == (source == "provider")
    assert any(record.name == chat_service.__name__ for record in caplog.records)
    for sensitive in (TEST_KEY, QUESTION, MEMORY, HISTORY[0]["content"], str(CHAT["patient_profile_id"])):
        assert sensitive not in caplog.text
        assert sensitive not in response.text


def test_incomplete_memory_does_not_drop_current_message(client, provider, monkeypatch):
    monkeypatch.setattr(chat_service.dialogue_vector_store, "search",
                        lambda **kwargs: [{"user_input": MEMORY, "score": 0.9}, None])
    assert client.post(ENDPOINT, json=CHAT).json()["is_fallback"] is False
    assert provider.await_args.kwargs["json"]["system"] == chat_service.SYSTEM_PROMPT


def test_deadline_cancels_stalled_post_and_next_chat_recovers(client, provider, monkeypatch):
    cancelled = threading.Event()

    async def stalled(*args, **kwargs):
        try:
            await asyncio.sleep(5)
            pytest.fail("The external call should have been cancelled")
        finally:
            cancelled.set()

    # HTTPX 대역 자체에는 소켓 제한이 없다. 외부 호출 전체의 제한을 검사한다.
    monkeypatch.setattr(chat_service, "GMS_TIMEOUT", 0.05)
    provider.side_effect = stalled
    response = client.post(ENDPOINT, json=CHAT)
    assert cancelled.is_set()
    assert response.json() == {"npc_message": chat_service.FALLBACK_RESPONSE, "is_fallback": True}
    provider.assert_awaited_once()
    provider.side_effect = None
    assert client.post(ENDPOINT, json=CHAT).json()["is_fallback"] is False


def test_caller_cancellation_is_not_a_fallback(provider):
    async def run():
        entered = asyncio.Event()

        async def wait_for_cancel(*args, **kwargs):
            entered.set()
            await asyncio.sleep(10)

        provider.side_effect = wait_for_cancel
        task = asyncio.create_task(chat_service.generate_response(7, QUESTION, []))
        await asyncio.wait_for(entered.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_lifespan_reuses_one_client_without_forwarding_cookies(monkeypatch, provider):
    created = []
    factory = dialogue.create_chat_client

    def track():
        shared = factory()
        created.append(shared)
        return shared

    monkeypatch.setattr(dialogue, "create_chat_client", track)
    monkeypatch.setattr(chat_service, "create_chat_client", track)
    app = FastAPI()
    app.include_router(dialogue.router, prefix="/api/v1")
    with TestClient(app) as api:
        assert api.post(ENDPOINT, json=CHAT).json()["is_fallback"] is False
        shared, = created
        example = httpx.Request("POST", f"{BASE_URL}/messages")
        shared.cookies.extract_cookies(httpx.Response(
            200, request=example, headers={"Set-Cookie": "session=synthetic; Path=/"}
        ))
        assert "cookie" not in shared.build_request("POST", example.url).headers
        assert api.post(ENDPOINT, json={**CHAT, "patient_profile_id": 8}).json()["is_fallback"] is False
        assert created == [shared] and not shared.is_closed
        assert provider.await_count == 2
    assert shared.is_closed
