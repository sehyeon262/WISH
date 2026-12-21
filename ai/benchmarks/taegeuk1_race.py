"""태극 1장 채점 캐시가 비어 있을 때 같은 자산을 동시에 요청하는 실험.

python benchmarks/taegeuk1_race.py --ai-root <비교할 ai 폴더> --output <새 JSON 파일>
각 버전을 별도 프로세스에서 실행한다. 신뢰하는 저장소의 가중치와 기준 자료만 사용한다.
저장 파일을 읽는 함수에 넣은 지연은 경합 재현용이며 응답 시간으로 해석하지 않는다.
"""
import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

WORKERS = 8
ROUNDS = 3
DELAY_MS = 80


def exercise(load, clear, library, path, validate):
    """같은 자산을 읽는 호출만 센다. 캐시 적중·실패 복구 검사는 측정 후 별도로 한다."""
    real_load = library.load
    rounds = []
    for _ in range(ROUNDS):
        clear()
        start = threading.Barrier(WORKERS, timeout=30)
        lock = threading.Lock()
        reads = 0

        def delayed(file, *args, **kwargs):
            nonlocal reads
            if isinstance(file, (str, os.PathLike)) and Path(file) == path:
                with lock:
                    reads += 1
                time.sleep(DELAY_MS / 1000)
            return real_load(file, *args, **kwargs)

        def worker():
            start.wait()  # 로더 안에서 서로 기다리면 단일 로드 구현에서 교착된다.
            return load()

        with patch.object(library, "load", delayed), ThreadPoolExecutor(WORKERS) as pool:
            jobs = [pool.submit(worker) for _ in range(WORKERS)]
            results = [job.result(timeout=60) for job in jobs]
            cold_reads = reads
            cached = load()
            if not cold_reads or reads != cold_reads or not any(cached is item for item in results):
                raise RuntimeError("Missing file read or cached instance was not reused")
        # 모든 참조를 유지한 상태에서 서로 다른 반환 객체 수와 실제 결과를 비교한다.
        validate(results)
        rounds.append({"reads": reads, "instances": len({id(item) for item in results})})

    clear()
    with patch.object(library, "load", side_effect=OSError("synthetic read failure")):
        try:
            load()
        except OSError as error:
            if str(error) != "synthetic read failure":
                raise
        else:
            raise RuntimeError("Cold call did not surface the injected error")
    recovered = load()
    if recovered is cached or load() is not recovered:
        raise RuntimeError("Retry did not populate a fresh cache")
    validate([cached, recovered])
    clear()
    return {"rounds": rounds, "retry_ok": True, "warm_reuse": True}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ai-root", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    root = args.ai_root.resolve()
    if args.output.exists() or not (root / "app/models/taegeuk1/loader.py").is_file():
        cli.error("Provide an ai source root and a new JSON file path")
    os.environ.update(CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    sys.path.insert(0, str(root))
    import numpy as np
    import torch
    from app.models.taegeuk1 import loader
    from app.services.taekwondo import stgcn_taegeuk1 as stgcn

    if any(not Path(module.__file__).resolve().is_relative_to(root) for module in (loader, stgcn)):
        raise RuntimeError("Wrong source tree")

    def check_resources(items):
        first = items[0]
        if "기본준비" not in first.class_names or first.prototypes.shape != (9, 3, 60, 29):
            raise RuntimeError("Unexpected prototype data")
        for item in items[1:]:
            if item.class_names != first.class_names or item.keypoint_names != first.keypoint_names:
                raise RuntimeError("Inconsistent resource labels")
            if item.body_part_report != first.body_part_report or item.similarity_report != first.similarity_report:
                raise RuntimeError("Inconsistent scoring reports")
            np.testing.assert_array_equal(item.prototypes, first.prototypes)

    def check_models(items):
        # 실제 추론은 로드 횟수 측정이 끝난 뒤 동일 입력으로 순차 실행한다.
        values = []
        with torch.inference_mode():
            for item in items:
                model, shape = (item[0], (1, 3, 60, 29)) if isinstance(item, tuple) else (item, (1, 60, 8))
                if model.training or next(model.parameters()).device.type != "cpu":
                    raise RuntimeError("Expected a CPU model in evaluation mode")
                values.append(model(torch.ones(shape)))
            for value in values:
                if not torch.isfinite(value).all():
                    raise RuntimeError("Invalid prediction")
                torch.testing.assert_close(value, values[0])

    action = "기본준비"
    weights = loader.CHECKPOINT_DIR / (action + loader.CHECKPOINT_SUFFIX)
    cases = {
        "lstm": (lambda: loader.get_model(action), torch, weights, check_models),
        "camera": (stgcn.load_taegeuk1_resources, np, stgcn.PROTOTYPES_PATH, check_resources),
        "stgcn": (stgcn.load_stgcn_model, torch, stgcn.STGCN_CHECKPOINT_PATH, check_models),
    }

    def clear():
        loader.get_model.cache_clear()
        stgcn.load_stgcn_model.cache_clear()
        stgcn.load_taegeuk1_resources.cache_clear()

    result = {}
    for name, (load, library, path, validate) in cases.items():
        result[name] = exercise(load, clear, library, path, validate)
        print(name, result[name], flush=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({"workers": WORKERS, "delay_ms": DELAY_MS, "cases": result}, stream, indent=2)


if __name__ == "__main__":
    main()
