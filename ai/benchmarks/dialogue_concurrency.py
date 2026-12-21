"""대화 라우터와 health만 사용하는 CPU 1워커 실험. 실제 모델과 가상 Claude를 쓴다.

Python 3.12, AI 의존성, psutil, 로컬 jhgan/ko-sroberta-multitask 디렉터리가 필요하다.
AI 모듈의 루트에서 실행하고 결과는 저장소 밖에 보관한다.

python benchmarks/dialogue_concurrency.py --model <model-dir> --output <result.json> [--warmup]

기준 커밋은 --warmup 없이, 변경본은 --warmup으로 각각 새 프로세스에서 실행한다.
검색 진입 신호 직후 보낸 /health의 지연을 측정한다. CPU와 RSS에는 부하 생성기도 포함된다.
burst는 묶음별 마지막 응답을 기다린 뒤 다음 묶음을 보낸다. 최대 처리량을 보장하지 않는다.
"""
import argparse
import json
import math
import os
import socket
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import uvicorn
from fastapi import FastAPI

AI = Path(__file__).resolve().parents[1]
TEXT = "강아지와 공원을 산책했어."
QUESTION = "강아지랑 또 산책하고 싶어."


def app_for_test(folder, model, searching):
    sys.path.insert(0, str(AI))
    from app.api.v1 import dialogue, health
    from app.services.dialogue import chat_service, embedder, vector_store

    embedder.MODEL_NAME = str(model)
    vector_store.VECTOR_STORE_BASE = folder / "vectors"

    async def mock(request):
        assert str(request.url) == "https://wish.invalid/v1/messages"
        assert TEXT in json.loads(request.content)["system"]
        return httpx.Response(200, json={"content": [{"type": "text", "text": "확인"}]})

    chat_service.httpx = SimpleNamespace(
        AsyncClient=partial(httpx.AsyncClient, transport=httpx.MockTransport(mock), trust_env=False),
        TimeoutException=httpx.TimeoutException, HTTPStatusError=httpx.HTTPStatusError,
    )
    real_search = chat_service._search_memories

    def signal_search(*args, **kwargs):
        searching.set()
        return real_search(*args, **kwargs)

    chat_service._search_memories = signal_search
    app = FastAPI(openapi_url=None)
    app.include_router(health.router, prefix="/api/v1")
    app.include_router(dialogue.router, prefix="/api/v1")
    allowed = {"/health", "/dialogue/chat", "/dialogue/embed-session"}
    app.router.routes[:] = [r for r in app.routes if r.path.removeprefix("/api/v1") in allowed]
    return app, embedder, vector_store.dialogue_vector_store


@contextmanager
def local_server(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, workers=1, ws="none", log_level="warning", access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 240
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Server startup failed")
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/api/v1/"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Server did not stop")


def elapsed(start):
    return round(1000 * (time.perf_counter() - start), 3)


def summary(values):
    ordered = sorted(values)
    return {"n": len(values), "mean_ms": round(sum(values)/len(values), 3),
            "p95_ms": ordered[math.ceil(0.95 * len(values)) - 1], "ms": values}


def measure(client, store, searching, results):
    def health():
        t = time.perf_counter()
        assert client.get("health").raise_for_status().json()["status"] == "ok"
        return elapsed(t)

    def save(pid, sid):
        data = {"patient_profile_id": pid, "session_id": sid, "npc_name": "YEONGCHEOL",
                "turns": [{"question_text": "뭐 했어?", "choice_text": TEXT},
                          {"question_text": "또?", "choice_text": "피아노를 연주했어."}]}
        t = time.perf_counter()
        reply = client.post("dialogue/embed-session", json=data).raise_for_status().json()
        assert reply["success"] and reply["embedded_turns"] == 2, reply
        return elapsed(t)

    def chat(pid):
        t = time.perf_counter()
        data = {"patient_profile_id": pid, "user_message": QUESTION}
        reply = client.post("dialogue/chat", json=data).raise_for_status().json()
        assert reply == {"npc_message": "확인", "is_fallback": False}, reply
        return elapsed(t)

    def check(pid, ids):
        index, docs = store._load(pid)
        assert index.ntotal == len(docs) == 2 * len(ids)
        assert sorted(d["session_id"] for d in docs) == sorted(list(ids)*2)

    health()
    results["first_embed_ms"] = save(1, 1)
    results["second_embed_ms"] = save(1, 2)
    print("first/second", results["first_embed_ms"], results["second_embed_ms"], flush=True)
    for pid in range(2, 9):
        save(pid, pid*10)
        save(pid, pid*10+1)
    for _ in range(3):
        chat(1)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for name, users in (("same", [21]*16), ("different", [31, 32, 33, 34]*4)):
            times = []
            for i in range(0, 16, 4):
                times.extend(pool.map(save, users[i:i+4], range(100+i, 104+i)))
            for pid in set(users):
                check(pid, [100+i for i, user in enumerate(users) if user == pid])
            results[name] = summary(times)

        # 같은 아이의 저장과 검색을 겹쳐 호출하고 파일과 채팅에 모두 기억이 남는지 확인한다.
        for i in range(8):
            pending = pool.submit(save, 1, 200+i)
            chat(1)
            pending.result()
        check(1, [1, 2, *range(200, 208)])
        results["mixed_pairs"] = 8

        idle, busy, chats = [], [], []
        for i in range(40):
            idle.append(health())
            searching.clear()
            future = pool.submit(chat, 2+i%7)
            if not searching.wait(10):
                raise RuntimeError("Memory search was not reached")
            busy.append(health())
            chats.append(future.result())
        results.update(idle=summary(idle), busy=summary(busy), chats=summary(chats))
        print("health p95 idle/busy", results["idle"]["p95_ms"], results["busy"]["p95_ms"], flush=True)

        for threads in (1, 2, 4, 8):
            start = time.perf_counter()
            durations = []
            for i in range(0, 24, threads):
                durations.extend(pool.map(chat, [2+j%7 for j in range(i, i+threads)]))
            results[f"burst_{threads}"] = dict(summary(durations), rps=round(24000/elapsed(start), 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--warmup", action="store_true")
    args = parser.parse_args()
    model, output = args.model.resolve(), args.output.resolve()
    if not __debug__ or not (model/"model.safetensors").is_file() or output.exists():
        parser.error("Use assertions, local safetensors, and a new output path")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      CUDA_VISIBLE_DEVICES="", GMS_ANTHROPIC_BASE_URL="https://wish.invalid/v1",
                      GMS_KEY="", DIALOGUE_EMBEDDING_WARMUP=str(args.warmup))
    proc = psutil.Process()
    searching = threading.Event()
    results = {"warmup": args.warmup}
    with tempfile.TemporaryDirectory() as temp:
        with chdir(temp):
            app, embedder, store = app_for_test(Path(temp), model, searching)
            t = time.perf_counter()
            with local_server(app) as url:
                results["startup_ms"] = elapsed(t)
                assert (embedder._model is not None) == args.warmup
                results["ready_rss_mib"] = round(proc.memory_info().rss/2**20, 2)
                with httpx.Client(base_url=url, trust_env=False, timeout=180) as client:
                    measure(client, store, searching, results)
                results["end_rss_mib"] = round(proc.memory_info().rss/2**20, 2)
                results["cpu_seconds"] = sum(proc.cpu_times()[:2])
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("PASS", output)


if __name__ == "__main__":
    main()
