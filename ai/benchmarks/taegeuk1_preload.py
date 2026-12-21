"""태극 1장 두 API의 최초 요청, 반복 요청, 파일 로딩과 프로세스 메모리를 비교한다.

ai/에서 requirements.txt와 psutil 설치 후 실행. 신뢰하는 저장소의 자산만 사용한다.
python benchmarks/taegeuk1_preload.py --baseline-ai <7a847e29의 ai 폴더> --output <새 폴더>
조건마다 프로세스를 새로 띄워 직접 API를 호출한다. 네트워크와 카메라 촬영은 제외한다.
uncached/lazy는 기존 코드에서 사전 준비를 끈 실험 조건이다. uncached는 매번 캐시도 비운다.
before는 기존 기본값, after는 변경 기본값, selective는 변경 후 /score 지연 로딩이다.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
CASES = [(route, mode) for route in ("camera", "score")
         for mode in ("uncached", "lazy", "before", "after", "selective")
         if route == "score" or mode in ("before", "after", "selective")]


def peak_mib(process):
    if sys.platform == "win32":
        return process.memory_info().peak_wset / 2**20
    import resource

    divisor = 2**20 if sys.platform == "darwin" else 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / divisor


def run_child(root, route, mode, repeats):
    sys.path.insert(0, str(root))
    import numpy as np
    import psutil
    import torch
    from fastapi.testclient import TestClient

    from app import main
    from app.models.taegeuk1 import loader
    from app.services.taekwondo import stgcn_taegeuk1 as camera
    from app.services.taekwondo.scoring import resources

    if not Path(main.__file__).resolve().is_relative_to(root) or torch.cuda.is_available():
        raise RuntimeError("Expected the selected source tree and CPU")
    counts = dict(lstm=0, prototype=0, stgcn=0, template=0)
    np_load, torch_load = np.load, torch.load

    def read_numpy(file, *args, **kwargs):
        if file == camera.PROTOTYPES_PATH:
            counts["prototype"] += 1
        elif isinstance(file, Path) and file.parent == resources.TEMPLATES_DIR:
            counts["template"] += 1
        return np_load(file, *args, **kwargs)

    def read_torch(file, *args, **kwargs):
        if file == camera.STGCN_CHECKPOINT_PATH:
            counts["stgcn"] += 1
        elif isinstance(file, Path) and file.parent == loader.CHECKPOINT_DIR:
            counts["lstm"] += 1
        return torch_load(file, *args, **kwargs)

    # 미리 직렬화한 고정 입력은 부모가 만든다. 자식의 모델/자료 캐시는 비어 있다.
    payload = Path(route + ".json").read_bytes()
    url = "/api/v1/taekwondo/" + ("score" if route == "score" else "taegeuk1/analyze")
    process = psutil.Process()
    result = dict(route=route, mode=mode, repeat_ms=[])
    with ExitStack() as stack:
        stack.enter_context(patch.object(np, "load", read_numpy))
        stack.enter_context(patch.object(torch, "load", read_torch))
        if mode in ("uncached", "lazy"):
            stack.enter_context(patch.object(loader, "load_all_models", lambda: {}))
            stack.enter_context(patch.object(resources, "preload_resources", lambda: None))
        # 앱 임포트와 TestClient 생성은 제외한다. 진입 시 실제 FastAPI lifespan이 실행된다.
        test = TestClient(main.app)
        start = perf_counter()
        client = stack.enter_context(test)
        result.update(startup_ms=(perf_counter() - start) * 1000,
                      rss_ready_mib=process.memory_info().rss / 2**20, reads_start=counts.copy())
        for i in range(repeats + 1):
            if mode == "uncached":
                loader.clear_model_cache()
                resources.clear_resource_cache()
            start = perf_counter()
            response = client.post(url, content=payload, headers={"content-type": "application/json"})
            elapsed = (perf_counter() - start) * 1000
            response.raise_for_status()
            if i == 0:
                result.update(first_ms=elapsed, response=response.json(), reads_first=counts.copy())
            else:
                if response.json() != result["response"]:
                    raise RuntimeError("Score changed between requests")
                result["repeat_ms"].append(elapsed)
        result.update(peak_mib=peak_mib(process), reads_total=counts.copy())
    Path("trial.json").write_text(json.dumps(result), encoding="utf-8")


def inputs(folder):
    import numpy as np
    assets = HERE.parent / "app/resources/taegeuk1"
    with np.load(assets / "stgcn/taegeuk1_prototypes.npz", allow_pickle=True) as data:
        # 학습 기준 시퀀스의 좌표를 카메라 좌표 범위로 옮긴 합성 입력이다.
        sequence = data["prototypes"][4].astype(np.float32)
        sequence[:2] = 0.5 + 0.15 * sequence[:2]
        camera = dict(movement_name=str(data["class_names"][4]), sequence=sequence.tolist(),
                      input_normalized=False, pass_threshold=80.0, session_id="bench")
    score = dict(action_name="기본준비", keypoints=np.load(assets / "templates/기본준비.npy").tolist())
    for route, payload in (("camera", camera), ("score", score)):
        (folder / (route + ".json")).write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--baseline-ai", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--rounds", type=int, default=3)
    cli.add_argument("--repeats", type=int, default=12)
    args = cli.parse_args()
    base, output = args.baseline_ai.resolve(), args.output.resolve()
    if not (base / "app/main.py").is_file() or output.exists() or args.rounds < 1 or args.repeats < 10:
        cli.error("Use the baseline tree, a new output path, positive rounds and at least 10 repeats")
    output.mkdir(parents=True)
    records = []
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        inputs(folder)
        for trial in range(1, args.rounds + 1):
            for route, mode in (CASES if trial % 2 else reversed(CASES)):
                root = HERE.parent if mode in ("after", "selective") else base
                env = dict(os.environ, OMP_NUM_THREADS="2", MKL_NUM_THREADS="2", CUDA_VISIBLE_DEVICES="",
                           HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", GMS_KEY="",
                           TAEKWONDO_SCORE_PRELOAD=str(mode != "selective"))
                subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, "--child",
                                str(root), route, mode, str(args.repeats)], cwd=folder, env=env,
                               check=True, timeout=180)
                item = json.loads((folder / "trial.json").read_text(encoding="utf-8"))
                if item["route"] != route or item["mode"] != mode:
                    raise ValueError("Wrong trial")
                records.append(dict(round=trial, **item))
                (output / "raw.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
                print(trial, route, mode, round(item["first_ms"], 2), item["reads_total"], flush=True)
    subprocess.run([sys.executable, "-B", str(HERE / "taegeuk1_report.py"), str(output)], check=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        run_child(Path(sys.argv[2]), sys.argv[3], sys.argv[4], int(sys.argv[5]))
    else:
        main()
