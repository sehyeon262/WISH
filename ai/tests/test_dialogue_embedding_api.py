import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.dialogue import router
from app.services.dialogue import vector_store as store


@pytest.mark.parametrize("case", ["ok", "empty", "embed", "index", "docs"])
def test_embedding(case, tmp_path, monkeypatch):

    def fail(*args):
        raise OSError("internal detail")

    monkeypatch.setattr(store, "VECTOR_STORE_BASE", tmp_path)

    monkeypatch.setattr(
        store, "embed_texts",
        lambda texts: np.ones((1, 2), dtype="float32")
    )

    if case == "embed":
        monkeypatch.setattr(store, "embed_texts", fail)
    elif case == "index":
        monkeypatch.setattr(store.faiss, "serialize_index", fail)
    elif case == "docs":
        monkeypatch.setattr(store.np, "savez", fail)

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    turn = {
        "question_text": "Hi",
        "choice_text": "Hello"
    }

    data = {
        "patient_profile_id": 7,
        "session_id": 42,
        "npc_name": "YEONGCHEOL",
        "turns": [] if case == "empty" else [turn],
    }

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/dialogue/embed-session",
            json=data
        )

    ok = case == "ok"

    assert response.status_code == 200

    assert response.json() == {
        "success": ok,
        "session_id": 42,
        "embedded_turns": 1 if ok else 0,
        "message": "임베딩 완료" if ok else "임베딩 실패",
    }

    if ok:
        index, docs = store.dialogue_vector_store._load(7)
        assert index.ntotal == len(docs) == 1
        assert docs[0]["session_id"] == 42


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "VECTOR_STORE_BASE", tmp_path)
    monkeypatch.setattr(
        store, "embed_texts", lambda texts: np.ones((len(texts), 2), dtype="float32")
    )
    return store.DialogueVectorStore()


TURNS = [{"question_text": "오늘은?", "choice_text": "좋아"}]


def test_replay_after_restart_and_conflict(memory, monkeypatch):
    memory.add_session(7, 42, "YEONGCHEOL", TURNS)
    restarted = store.DialogueVectorStore()
    monkeypatch.setattr(store, "embed_texts", lambda _: pytest.fail("duplicate inference"))
    restarted.add_session(7, 42, "YEONGCHEOL", TURNS)
    with pytest.raises(ValueError, match="Conflicting"):
        restarted.add_session(7, 42, "YEONGCHEOL", TURNS * 2)
    index, docs = restarted._load(7)
    assert index.ntotal == len(docs) == 1


def test_failed_replace_preserves_old_snapshot(memory, monkeypatch):
    memory.add_session(7, 42, "YEONGCHEOL", TURNS)
    path = memory._snapshot_path(7)
    before = path.read_bytes()

    def fail(*args):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(store.os, "replace", fail)
        with pytest.raises(OSError):
            memory.add_session(7, 43, "YEONGCHEOL", TURNS)
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]
    memory.add_session(7, 43, "YEONGCHEOL", TURNS)
    assert [d["session_id"] for d in memory._load(7)[1]] == [42, 43]


def test_concurrent_replay(memory):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda sid: memory.add_session(7, sid, "YEONGCHEOL", TURNS),
                      [42, 43, 42, 43]))
    index, docs = memory._load(7)
    assert index.ntotal == 2
    assert sorted(d["session_id"] for d in docs) == [42, 43]


def test_legacy_pair_migrates_on_write(memory, monkeypatch):
    index = store.faiss.IndexFlatIP(2)
    index.add(np.array([[1, 0]], dtype="float32"))
    store.faiss.write_index(index, str(memory._index_path(7)))
    with pytest.raises(FileNotFoundError):
        memory.add_session(7, 42, "YEONGCHEOL", TURNS)
    with memory._docs_path(7).open("wb") as f:
        store.pickle.dump([{"session_id": 41}], f)
    memory.add_session(7, 42, "YEONGCHEOL", TURNS)
    assert memory.has_data(7)
    assert memory._snapshot_path(7).exists()
    monkeypatch.setattr(store, "embed_text", lambda _: np.array([1, 0], dtype="float32"))
    assert {r["session_id"] for r in memory.search(7, "오늘")} == {41, 42}
