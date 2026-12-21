"""WISH 자유 대화의 검색 품질, 전달 분량과 로컬 API 응답 시간을 함께 측정한다.

ai/에서 전체 Git 이력, Python 3.12와 requirements.txt 의존성, 로컬 모델을 준비한다.
python benchmarks/rag_calibration.py --model <로컬 모델> --output calibration.csv
python benchmarks/dialogue_rag.py --model <같은 모델> --output <새 폴더>
python benchmarks/rag_report.py <측정 폴더>

대조군은 Git의 기존 채팅 서비스다. all은 검색 대신 한 프로필의 자료 전체를 읽는 가상 조건이다.
임베딩과 FAISS 검색은 실제로 수행하고 외부 AI는 HTTPX 메모리 전송으로 대체한다.
proxy_tokens는 한국어 임베딩 모델의 토크나이저로 센 본문 단위이며 청구 토큰이 아니다.
"""
import argparse
import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
from contextlib import chdir
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tokenizers import Tokenizer

from rag_calibration import prepare, seed
from rag_cases import cases

BEFORE = "c304d3a03becbbe9a7d54a5e9c99ce3422f050fe"
HERE = Path(__file__).resolve().parent
HISTORY = [{"role": "user", "content": "안녕, 영철아!"}, {"role": "assistant", "content": "반가워!"}]
MODES = ("all", "top3", "budget")


def load_baseline(work):
    path = work / "original_chat.py"
    path.write_bytes(subprocess.check_output(
        ["git", "show", BEFORE + ":ai/app/services/dialogue/chat_service.py"], cwd=HERE))
    spec = importlib.util.spec_from_file_location("original_chat", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def distractors():
    # 100건 조건에서만 추가하는 8 × 11개의 별도 주제. 전부 서로 다른 문장이다.
    colors = "초록 주황 하늘 노랑 분홍 남색 보라 연두".split()
    shapes = "하트 네모 세모 별 나뭇잎 꽃 물결 달 무지개 해 마름모".split()
    return [f"오늘 수첩에 {color} 빛깔 {shape} 모양 스티커를 붙였어." for color in colors for shape in shapes]


def measure(api, dialogue, original, current, store, tokenizer, captured, size, facts, case, mode):
    query, target = case
    service = current if mode == "budget" else original

    retrieved = []
    original_search = service._search_memories

    def search(profile, message):
        if mode == "all":
            return store._load(profile)[1]
        result = original_search(profile, message)
        retrieved.extend(result)
        return result

    payload = {"patient_profile_id": size, "user_message": query, "conversation_history": HISTORY}
    with patch.object(dialogue, "generate_response", service.generate_response), \
            patch.object(service, "_search_memories", search):
        start = perf_counter()
        response = api.post("/api/v1/dialogue/chat", json=payload)
        elapsed_ms = (perf_counter() - start) * 1000
    response.raise_for_status()
    if response.json() != {"npc_message": "반가워", "is_fallback": False} or len(captured) != 1:
        raise RuntimeError("Expected one successful mock response")
    raw = captured.pop()
    body = json.loads(raw)
    if (body["messages"] != [*HISTORY, {"role": "user", "content": query}]
            or body["model"] != "claude-haiku-4-5-20251001" or body["max_tokens"] != 256
            or not body["system"].startswith(original.SYSTEM_PROMPT)):
        raise RuntimeError("Unexpected prompt or model change")

    block = body["system"].removeprefix(original.SYSTEM_PROMPT)
    labels = {f"- {text} (with YEONGCHEOL)": i for i, text in enumerate(facts)}
    selected = [labels[line] for line in block.splitlines() if line.startswith("- ")]
    # 검색 오류로 빈 목록을 받았을 때 입력이 작아진 것을 선별 성과로 세지 않는다.
    if mode != "all" and len(retrieved) != 3:
        raise RuntimeError("Expected three candidates before filtering")
    rankings = [facts.index(m["user_input"]) for m in retrieved]
    if mode == "top3" and selected != rankings:
        raise RuntimeError("Baseline did not send all candidates")
    texts = [body["system"], *(m["content"] for m in body["messages"])]
    tokens = sum(len(tokenizer.encode(text, add_special_tokens=False).ids) for text in texts)
    return {
        "expected": -1 if target is None else target, "selected": ",".join(map(str, selected)),
        "candidates": ",".join(map(str, rankings)),
        "scores": ",".join(f"{m['score']:.7f}" for m in retrieved),
        "body_bytes": len(raw), "memory_bytes": len(block.encode("utf-8")), "proxy_tokens": tokens,
        "elapsed_ms": round(elapsed_ms, 6),
    }


def experiment(model, output, rounds, work):
    store = prepare(model, work)
    from app.api.v1 import dialogue
    from app.services.dialogue import chat_service

    original = load_baseline(work)
    tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    captured = []

    def respond(request):
        captured.append(request.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "반가워"}]})

    def mock_client():
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)

    rows = []
    memories, questions = cases("holdout")
    app = FastAPI()
    app.include_router(dialogue.router, prefix="/api/v1")
    with patch.object(dialogue, "create_chat_client", mock_client), TestClient(app) as api:
        for size in (12, 100):
            facts = memories if size == 12 else memories + distractors()
            if len(set(facts)) != size:
                raise ValueError("Check fixture size")
            seed(store, size, facts)
            args = api, dialogue, original, chat_service, store, tokenizer, captured, size, facts
            for mode in MODES:
                measure(*args, questions[0], mode)
            for run in range(1, rounds + 1):
                for qid, case in enumerate(questions):
                    shift = (qid + run - 1) % len(MODES)
                    for mode in MODES[shift:] + MODES[:shift]:
                        result = measure(*args, case, mode)
                        rows.append(dict(size=size, mode=mode, round=run, qid=qid, **result))
                print("Completed", size, run, flush=True)
    with (output / "samples.csv").open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--rounds", type=int, default=3)
    args = cli.parse_args()
    model, output = args.model.resolve(), args.output.resolve()
    if args.rounds < 1 or output.exists():
        cli.error("Choose a new output directory and positive rounds")
    output.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as temp, chdir(temp):
        experiment(model, output, args.rounds, Path(temp))
    subprocess.run([sys.executable, str(HERE / "rag_report.py"), str(output)], check=True)


if __name__ == "__main__":
    main()
