"""자유 대화 API의 외부 장애를 격리된 로컬 HTTP 서버로 재현한다.

Python 3.12에서 ai/ 의존성과 psutil을 설치하고 ai/에서 실행한다.
python benchmarks/dialogue_resilience.py --output <새 JSON 경로>
기존 커밋은 같은 스크립트에 --ai-root <62411472의 ai 디렉터리>를 전달한다.
--deadline-only --rounds 1 --budget-ms 5000 으로 기본 5초 조건을 따로 확인한다.
--burst-only --connections 4 로 연결 상한만 바꿔 동시 요청을 비교할 수 있다.
외부 AI·모델·사용자 데이터는 쓰지 않는다. 한 번에 하나의 프로세스만 측정한다.
"""
import argparse
import asyncio
import json
import logging
import math
import os
import statistics
import sys
import tempfile
from contextlib import chdir
from pathlib import Path
from time import perf_counter

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from dialogue_concurrency import local_server


ANSWER = "테스트 답변"
MEMORY = "가상 산책"
NORMAL = {"content": [{"type": "text", "text": ANSWER}]}


class Provider:
    def __init__(self, budget):
        self.budget = budget
        self.app = FastAPI(openapi_url=None)
        self.app.post("/api/v1/messages")(self.messages)
        self.peers = set()
        self.calls = 0
        self.errors = 0
        self.outstanding = 0
        self.peak = 0

    async def fragments(self):
        # 각각의 간격은 예산보다 짧아도 전체 본문은 예산의 1.6배가 걸린다.
        for _ in range(4):
            yield b" "
            await asyncio.sleep(self.budget * 0.4)
        yield json.dumps(NORMAL).encode()

    async def messages(self, request: Request):
        payload = await request.json()
        mode = payload["messages"][-1]["content"]
        self.calls += 1
        self.peers.add(request.client.port)
        has_memory = MEMORY in payload["system"]
        if (has_memory != (mode != "search_error") or
                request.headers.get("x-api-key") != "local-test-only" or
                request.headers.get("cookie")):
            self.errors += 1
            return Response(status_code=400)
        if mode in ("429", "500"):
            return Response(status_code=int(mode))
        if mode == "malformed":
            return Response(b"{", media_type="application/json")
        if mode == "empty":
            return {"content": []}
        if mode == "trickle":
            return StreamingResponse(self.fragments(), media_type="application/json")
        if mode == "silent":
            await asyncio.sleep(self.budget * 1.5)
        if mode == "burst":
            self.outstanding += 1
            self.peak = max(self.peak, self.outstanding)
            try:
                await asyncio.sleep(0.04)
            finally:
                self.outstanding -= 1
        response = JSONResponse(NORMAL)
        response.set_cookie("synthetic", "must-not-propagate")
        return response


def memory(**kwargs):
    if kwargs["query"] == "search_error":
        raise OSError("fake error")
    return [{"npc_name": "NPC", "user_input": MEMORY, "score": 0.9}]


def distribution(ms):
    return dict(n=len(ms), mean_ms=round(statistics.mean(ms), 2),
                p95_ms=round(sorted(ms)[math.ceil(len(ms)*0.95)-1], 2), ms=ms)


def verify(samples):
    # trickle은 기존 구현과 변경 구현의 결과가 달라야 하므로 측정값을 직접 비교한다.
    for case, row in samples.items():
        if case in ("health", "recovery"):
            continue
        if row["calls"] != row["n"]:
            raise RuntimeError(f"{case}: unexpected number of provider requests")
        if case != "trickle":
            expected = 0 if case in ("normal", "search_error", "burst") else row["n"]
            if row["fallbacks"] != expected:
                raise RuntimeError(f"{case}: unexpected number of fallback replies")


async def exercise(url, fake, args, fallback):
    async with httpx.AsyncClient(base_url=url, timeout=30, trust_env=False) as client:
        async def chat(case):
            start = perf_counter()
            r = await client.post("dialogue/chat", json={"patient_profile_id": 1, "user_message": case})
            data = r.json()
            elapsed = round(1000 * (perf_counter()-start), 3)
            r.raise_for_status()
            used = data["is_fallback"]
            if type(used) is not bool or data["npc_message"] != (fallback if used else ANSWER):
                raise RuntimeError(f"Unexpected response for {case}")
            return elapsed, used

        if (await chat("normal"))[1]:
            raise RuntimeError("Warm-up failed")
        samples = {}
        cases = [] if args.burst_only else ["silent", "trickle"]
        if not args.deadline_only and not args.burst_only:
            cases = ["normal", "search_error", "429", "500", "malformed", "empty", *cases]
        for case in cases:
            fake.peers.clear()
            calls = fake.calls
            rows = [await chat(case) for _ in range(args.rounds)]
            samples[case] = dict(**distribution([ms for ms, _ in rows]),
                                  fallbacks=sum(f for _, f in rows), calls=fake.calls-calls,
                                  source_ports=len(fake.peers))
            print(case, {k:v for k,v in samples[case].items() if k != "ms"}, flush=True)
        if not args.deadline_only:
            fake.peak = 0
            fake.peers.clear()
            rows, health = [], []
            calls = fake.calls
            start = perf_counter()
            for _ in range(args.batches):
                tasks = [asyncio.create_task(chat("burst")) for _ in range(args.width)]
                await asyncio.sleep(0.02)
                t = perf_counter()
                (await client.get("health")).raise_for_status()
                health.append(round(1000 * (perf_counter()-t), 3))
                rows.extend(await asyncio.gather(*tasks))
            duration = perf_counter()-start
            samples["burst"] = dict(**distribution([ms for ms, _ in rows]),
                                    fallbacks=sum(f for _, f in rows), calls=fake.calls-calls,
                                    source_ports=len(fake.peers), peak=fake.peak,
                                    replies_per_second=round(len(rows)/duration, 2))
            samples["health"] = distribution(health)
            for case in ("burst", "health"):
                print(case, {k:v for k,v in samples[case].items() if k != "ms"}, flush=True)
        samples["recovery"] = (await chat("normal"))[1] is False
        if fake.errors or not samples["recovery"]:
            raise RuntimeError("Invalid prompt, credentials, session isolation or recovery")
        verify(samples)
        return samples


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--ai-root", type=Path, default=Path(__file__).resolve().parents[1])
    cli.add_argument("--budget-ms", type=int, default=500)
    cli.add_argument("--rounds", type=int, default=20)
    cli.add_argument("--width", type=int, default=8)
    cli.add_argument("--batches", type=int, default=20)
    cli.add_argument("--connections", type=int, default=4)
    subset = cli.add_mutually_exclusive_group()
    subset.add_argument("--deadline-only", action="store_true")
    subset.add_argument("--burst-only", action="store_true")
    args = cli.parse_args()
    if args.output.exists() or min(args.rounds, args.width, args.budget_ms, args.batches, args.connections) < 1:
        cli.error("Use a new result path and positive values")
    ai_root = args.ai_root.resolve()
    if not (ai_root / "app/api/v1/dialogue.py").is_file():
        cli.error("Missing AI source")
    sys.path.insert(0, str(ai_root))
    budget = args.budget_ms / 1000
    fake = Provider(budget)
    logging.getLogger("app.services.dialogue.chat_service").setLevel(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as tmp, chdir(tmp), local_server(fake.app) as provider:
        os.environ.update(GMS_KEY="local-test-only", GMS_ANTHROPIC_BASE_URL=provider.rstrip("/"),
                          GMS_ANTHROPIC_TIMEOUT_SECONDS="5", DIALOGUE_EMBEDDING_WARMUP="false",
                          DIALOGUE_CHAT_MAX_CONNECTIONS=str(args.connections),
                          HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", NO_PROXY="127.0.0.1")
        from app.api.v1 import dialogue, health
        from app.services.dialogue import chat_service

        if chat_service.GMS_BASE_URL != provider.rstrip("/"):
            raise RuntimeError("Provider must be local")
        if args.budget_ms != 5000:
            chat_service.GMS_TIMEOUT = budget
        chat_service.dialogue_vector_store.search = memory
        api = FastAPI(openapi_url=None)
        api.include_router(dialogue.router, prefix="/api/v1")
        api.include_router(health.router, prefix="/api/v1")
        api.router.routes[:] = [route for route in api.routes
                                if route.path in ("/api/v1/dialogue/chat", "/api/v1/health")]
        with local_server(api) as url:
            samples = asyncio.run(exercise(url, fake, args, chat_service.FALLBACK_RESPONSE))
    results = dict(budget_ms=args.budget_ms, rounds=args.rounds, width=args.width,
                   batches=args.batches, pool_limit=getattr(chat_service, "CHAT_MAX_CONNECTIONS", None),
                   samples=samples)
    with args.output.open("x", encoding="utf-8") as target:
        json.dump(results, target, indent=2)


if __name__ == "__main__":
    run()
