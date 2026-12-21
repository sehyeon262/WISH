"""과거 기억의 선별 기준과 외부 전송 직전의 실제 채팅 본문을 검사한다."""

import asyncio
import json
import math

import httpx
import pytest

from app.schemas.dialogue_chat import ConversationTurn
from app.services.dialogue import chat_service as chat


def memory(text, score=1.0, npc="YEONGCHEOL"):
    return {"user_input": text, "npc_name": npc, "score": score}


def test_score_boundary_and_cosine_roundoff():
    below = math.nextafter(chat.MEMORY_MIN_SCORE, -math.inf)
    prompt = chat._build_system_prompt([
        memory("반올림", 1.0000001),
        memory("경계값", chat.MEMORY_MIN_SCORE),
        memory("미달", below),
    ])
    assert "반올림" in prompt and "경계값" in prompt
    assert "미달" not in prompt


@pytest.mark.parametrize("score", [None, True, "1.0", math.nan, math.inf, -math.inf, 1.5, -1.5])
def test_invalid_score_never_adds_context(score):
    assert chat._build_system_prompt([memory("가상 기억", score)]) == chat.SYSTEM_PROMPT


def test_incomplete_memories_do_not_leave_a_heading():
    for item in (
        None, {}, {"user_input": "점수 없음", "npc_name": "NPC"},
        memory(" \n"), memory(1), memory("친구", npc="\t "), memory("친구", npc=None),
    ):
        assert chat._build_system_prompt([item]) == chat.SYSTEM_PROMPT


def test_duplicate_across_characters_keeps_first_ranked_memory():
    prompt = chat._build_system_prompt([
        memory("해변에 갔어"),
        memory("  해변에\n  갔어  ", npc="JOEUN"),
        memory("소라를 주웠어"),
    ])
    assert prompt.count("해변에") == 1
    assert "YEONGCHEOL" in prompt and "JOEUN" not in prompt
    assert "소라를 주웠어" in prompt


def test_at_most_three_memories_in_rank_order():
    labels = ["꼬리별", "북두칠성", "초승달", "은하수"]
    prompt = chat._build_system_prompt([memory(text) for text in labels])
    assert prompt.index(labels[0]) < prompt.index(labels[1]) < prompt.index(labels[2])
    assert labels[3] not in prompt


def test_single_500_hangul_memory_fits_with_heading_and_name():
    text = "한" * 500
    prompt = chat._build_system_prompt([memory(text)])
    assert text in prompt
    assert len(prompt.removeprefix(chat.SYSTEM_PROMPT).encode()) <= chat.MEMORY_MAX_BYTES


def test_exact_utf8_budget_includes_heading_and_character_name():
    # 실제 서식의 크기를 재서 제목이나 기호의 변경과 무관하게 경계를 검증한다.
    sample = chat._build_system_prompt([memory("나")])
    overhead = len(sample.removeprefix(chat.SYSTEM_PROMPT).encode()) - len("나".encode())
    count, extra = divmod(chat.MEMORY_MAX_BYTES - overhead, 3)
    text = "나" * count + "!" * extra
    prompt = chat._build_system_prompt([memory(text)])
    assert prompt.startswith(chat.SYSTEM_PROMPT) and text in prompt
    assert len(prompt.removeprefix(chat.SYSTEM_PROMPT).encode()) == 1600
    assert chat._build_system_prompt([memory(text + "!")]) == chat.SYSTEM_PROMPT


def test_skip_whole_line_if_it_exceeds_remaining_bytes_then_try_shorter_one():
    first = "배" * 300
    second = "🍎" * 200
    prompt = chat._build_system_prompt([memory(first), memory(second), memory("수박")])
    assert first in prompt and "수박" in prompt
    assert "🍎" not in prompt
    assert len(prompt.removeprefix(chat.SYSTEM_PROMPT).encode()) <= chat.MEMORY_MAX_BYTES


@pytest.mark.parametrize("relevant", [True, False])
def test_memory_budget_preserves_current_question_and_all_twenty_turns(monkeypatch, relevant):
    question = "별" * 500
    history = [
        ConversationTurn(role="user" if i % 2 == 0 else "assistant", content=f"가상 대화 {i}")
        for i in range(20)
    ]
    expected = [t.model_dump() for t in history] + [{"role": "user", "content": question}]
    calls = []
    requests = []

    def search(patient_profile_id, query, top_k):
        calls.append((patient_profile_id, query, top_k))
        return [memory("망원경", 1.0 if relevant else 0.0), memory("무관한 문장", 0.0)]

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "반가워"}]})

    monkeypatch.setattr(chat.dialogue_vector_store, "search", search)
    monkeypatch.setattr(chat, "GMS_BASE_URL", "https://wish.invalid/v1")
    monkeypatch.setattr(chat, "GMS_API_KEY", "synthetic-test-key")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            return await chat.generate_response(42, question, history, client=client)

    assert asyncio.run(run()) == ("반가워", False)
    assert calls == [(42, question, 3)]
    body, = requests
    assert body["messages"] == expected
    assert "무관한 문장" not in body["system"]
    assert ("망원경" in body["system"]) == relevant
    if not relevant:
        assert body["system"] == chat.SYSTEM_PROMPT
