"""실행 중인 서버에서 기준 자료의 캐시 유무만 바꾸며 같은 카메라 채점을 번갈아 비교한다.

python benchmarks/taegeuk1_camera_pairs.py --output <새 JSON 경로>
새 프로세스에서 측정하는 최초 요청 실험과 구분한다.
"""
import argparse
import json
import os
import sys
import tempfile
from contextlib import chdir
from pathlib import Path
from statistics import median
from time import perf_counter

from fastapi.testclient import TestClient

from taegeuk1_preload import HERE, inputs


def compare(client, load, payload):
    def send():
        start = perf_counter()
        response = client.post("/api/v1/taekwondo/taegeuk1/analyze", content=payload,
                               headers={"content-type": "application/json"})
        elapsed_ms = (perf_counter() - start) * 1000
        response.raise_for_status()
        return response.json(), elapsed_ms

    expected, _ = send()
    pairs = []
    for i in range(30):
        pair = {}
        for mode in (("hit", "miss") if i % 2 else ("miss", "hit")):
            load.cache_clear()
            if mode == "hit":
                load()
            initial = load.cache_info().misses
            body, elapsed = send()
            if body != expected or load.cache_info().misses - initial != int(mode == "miss"):
                raise RuntimeError("Response or cache status mismatch")
            pair[mode] = elapsed
        pairs.append(pair)
    result = {key + "_median_ms": median(p[key] for p in pairs) for key in ("miss", "hit")}
    result["faster_hits"] = sum(p["hit"] < p["miss"] for p in pairs)
    return dict(**result, pairs=pairs, response=expected)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", required=True, type=Path)
    output = cli.parse_args().output.resolve()
    if output.exists():
        cli.error("Use a new output file")
    os.environ.update(CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="2", MKL_NUM_THREADS="2",
                      TAEKWONDO_SCORE_PRELOAD="true", GMS_KEY="")
    sys.path.insert(0, str(HERE.parent))
    with tempfile.TemporaryDirectory() as temp, chdir(temp):
        from app.main import create_app
        from app.services.taekwondo.stgcn_taegeuk1 import load_taegeuk1_resources

        inputs(Path(temp))
        with TestClient(create_app()) as client:
            result = compare(client, load_taegeuk1_resources, Path("camera.json").read_bytes())
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    print({key: result[key] for key in ("miss_median_ms", "hit_median_ms", "faster_hits")})


if __name__ == "__main__":
    main()
