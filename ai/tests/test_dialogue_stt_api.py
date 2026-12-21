"""Exercise the actual STT route without a microphone, credentials or external traffic."""

import asyncio
import logging
from email import policy
from email.parser import BytesParser

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import dialogue
from app.services.dialogue import stt_service as stt

URL = "/api/v1/dialogue/transcribe"
LIMIT = 5 * 1024 * 1024
FALLBACK = {"text": "", "is_fallback": True}
app = FastAPI()
app.include_router(dialogue.router, prefix="/api/v1")


@pytest.fixture
def proxy(monkeypatch):
    calls = []
    monkeypatch.setattr(stt, "GMS_API_KEY", "test-only")
    monkeypatch.setattr(stt, "GMS_OPENAI_BASE_URL", "https://test.invalid/v1")
    monkeypatch.setattr(stt, "WHISPER_MODEL", "whisper-1")
    monkeypatch.setattr(stt, "WHISPER_LANGUAGE", "ko")
    monkeypatch.setattr(stt, "WHISPER_PROMPT", "등대")
    client = httpx.AsyncClient

    def arrange(reply):
        async def send(request):
            calls.append(request)
            if isinstance(reply, Exception):
                raise reply
            if callable(reply):
                return await reply(request)
            return reply

        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(send), **kw)
        )
        return calls

    return arrange


def post(data=b"test", name="voice.webm", mime="audio/webm"):
    with TestClient(app) as client:
        return client.post(URL, files={"file": (name, data, mime)})


@pytest.mark.parametrize("ext", ["webm", "mp4", "ogg"])
def test_forwards_audio_with_korean_options(proxy, ext):
    calls = proxy(httpx.Response(200, json={"text": "  안녕  "}))
    name = f"audio.{ext}"
    mime = f"audio/{ext}"
    response = post(b"voice", name, mime)
    assert response.status_code == 200
    assert response.json() == {"text": "안녕", "is_fallback": False}
    request, = calls
    assert request.url == "https://test.invalid/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer test-only"
    header = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    parts = BytesParser(policy=policy.default).parsebytes(header + request.content)
    fields = {p.get_param("name", header="content-disposition"): p for p in parts.iter_parts()}
    assert fields["file"].get_filename() == name
    assert fields["file"].get_content_type() == mime
    assert fields["file"].get_payload(decode=True) == b"voice"
    assert {k: v.get_payload(decode=True).decode() for k, v in fields.items() if k != "file"} == {
        "model": "whisper-1", "language": "ko", "temperature": "0", "prompt": "등대"
    }


@pytest.mark.parametrize("size", [1, LIMIT])
def test_size_boundary_is_inclusive(proxy, size):
    calls = proxy(httpx.Response(200, json={"text": "기록"}))
    assert post(b"x" * size).json() == {"text": "기록", "is_fallback": False}
    assert len(calls) == 1


def test_oversize_stays_local(proxy):
    calls = proxy(httpx.Response(200, json={"text": "unexpected"}))
    assert post(b"x" * (LIMIT + 1)).status_code == 413
    assert not calls


def test_empty_file_stays_local(proxy):
    calls = proxy(httpx.Response(200, json={"text": "unexpected"}))
    response = post(b"")
    assert response.status_code == 200 and response.json() == FALLBACK
    assert not calls


def test_missing_file_is_invalid(proxy):
    calls = proxy(httpx.Response(200))
    with TestClient(app) as client:
        assert client.post(URL).status_code == 422
    assert not calls


@pytest.mark.parametrize("key", ["", "  "])
def test_missing_key_stays_local(monkeypatch, proxy, key):
    calls = proxy(httpx.Response(200, json={"text": "unexpected"}))
    monkeypatch.setattr(stt, "GMS_API_KEY", key)
    assert post().json() == FALLBACK
    assert not calls


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, json={"text": " "}),
        httpx.Response(200, json={"text": 123}),
        httpx.Response(200, json=[]),
        httpx.Response(200, text="not-json"),
        httpx.Response(429, text="sample-private-marker"),
        httpx.Response(503, text="sample-private-marker"),
        httpx.ConnectError("sample-private-marker"),
        httpx.ReadTimeout("sample-private-marker"),
    ],
    ids=["blank", "number", "array", "invalid-json", "rate", "unavailable", "network", "timeout"],
)
def test_one_attempt_with_safe_fallback(proxy, reply, caplog):
    calls = proxy(reply)
    with caplog.at_level(logging.INFO, logger=stt.__name__):
        response = post()
    assert response.status_code == 200 and response.json() == FALLBACK
    assert len(calls) == 1
    assert "sample-private-marker" not in caplog.text


def test_total_deadline_cancels_slow_response(monkeypatch, proxy):
    cancelled = []

    async def slow(request):
        try:
            await asyncio.sleep(0.35)
            return httpx.Response(200, json={"text": "늦은 결과"})
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    calls = proxy(slow)
    monkeypatch.setattr(stt, "WHISPER_TIMEOUT", 0.1)
    assert post().json() == FALLBACK
    assert len(calls) == 1 and cancelled == [True]


def test_caller_cancellation_is_not_converted_to_fallback(proxy):
    async def scenario():
        pending = asyncio.Event()

        async def wait_for_cancellation(request):
            pending.set()
            await asyncio.Event().wait()

        proxy(wait_for_cancellation)
        task = asyncio.create_task(stt.transcribe_audio(b"audio", "audio.webm", "audio/webm"))
        await asyncio.wait_for(pending.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
