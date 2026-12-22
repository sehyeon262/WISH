"""Replay synthetic frames on a local AI checkout. No camera or live server required.

From ai/: python benchmarks/gymnastics_replay_probe.py --out results.json
Use a new process with --ai-dir /other/ai per revision. --layout-only skips HTTP.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

# Independent expected wire order. Do not derive expectations from the serializer.
NAMES = (
    "LEFT_SHOULDER", "RIGHT_SHOULDER", "LEFT_ELBOW", "RIGHT_ELBOW",
    "LEFT_WRIST", "RIGHT_WRIST", "LEFT_HIP", "RIGHT_HIP",
    "LEFT_KNEE", "RIGHT_KNEE", "LEFT_ANKLE", "RIGHT_ANKLE",
)
ROUTES = (
    "march", "side-step", "diagonal-body-punch", "diagonal-face-punch", "squat",
    "daniel-forward-press", "daniel-forward-bend", "daniel-upward-press",
    "daniel-left-side-bend", "daniel-right-side-bend",
)
URL = "/api/v1/gymnastics/{}/evaluate"


def sample(mirrored, timestamp=1000):
    # Unique depth and visibility values let us follow each point even after reflection.
    return {
        "timestamp_ms": timestamp, "mirrored": mirrored,
        "landmarks": [
            dict(name=name, x=0.4 if i % 2 == 0 else 0.6, y=0.3 + 0.1 * (i // 2),
                 z=i * 0.01, visibility=round(0.64 + 0.02 * i, 2))
            for i, name in enumerate(NAMES)
        ],
    }


def check_slots(pose, expected):
    points = pose["landmarks"]
    layout_ok = [p["name"] for p in points] == list(NAMES)
    if not layout_ok:
        return False, False
    for p, source in zip(points, expected):
        if source is None:
            if (p["x"], p["y"], p["z"], p["confidence"]) != (None, None, None, 0):
                return True, False
        elif p["confidence"] != source or p["x"] is None or p["y"] is None:
            return True, False
    return True, True


def layout_sweep(shared, request_type, mirrored):
    """All visibility subsets in the normalizer and formatter, not HTTP requests."""
    counts = {"total": 0, "layout_ok": 0, "identity_ok": 0}
    digest = hashlib.sha256()
    frame = sample(mirrored)
    visible = [p["visibility"] for p in frame["landmarks"]]
    for mask in range(1 << len(NAMES)):
        for i, point in enumerate(frame["landmarks"]):
            point["visibility"] = visible[i] if mask & (1 << i) else 0
        digest.update(json.dumps(frame, separators=(",", ":")).encode())
        normalized = shared.normalizer.normalize(request_type(**frame))
        pose = shared.to_motion_replay_pose_response(normalized).model_dump()
        expected = [p["visibility"] or None for p in frame["landmarks"]]
        # Each successive pair is left, right. Swap indexes, not names.
        layout, identity = check_slots(pose, [expected[i ^ int(mirrored)] for i in range(12)])
        counts["total"] += 1
        counts["layout_ok"] += layout
        counts["identity_ok"] += identity
    return {**counts, "inputs_sha256": digest.hexdigest()}


def api_cases(client):
    for route in ROUTES:
        for mirrored in (False, True):
            for kind in ("omitted", "low", "boundary"):
                for i, joint in enumerate(NAMES):
                    frame = sample(mirrored)
                    points = frame["landmarks"]
                    expected = [p["visibility"] for p in points]
                    if kind == "omitted":
                        points.pop(i)
                        expected[i] = None
                    else:
                        points[i]["visibility"] = 0.24 if kind == "low" else 0.25
                        expected[i] = None if kind == "low" else 0.25
                    url = URL.format(route)
                    body = json.dumps({"frame": frame}).encode()
                    response = client.post(url, content=body, headers={"Content-Type": "application/json"})
                    response.raise_for_status()
                    result = response.json()
                    pose = result["normalized_pose"]
                    meta = result["replay_metadata"]
                    layout, identity = check_slots(pose, [expected[j ^ int(mirrored)] for j in range(12)])
                    yield {
                        "route": route, "mirrored": mirrored, "kind": kind, "joint": joint,
                        "input_sha256": hashlib.sha256(url.encode() + body).hexdigest(),
                        "http": response.status_code, "layout_ok": layout, "identity_ok": identity,
                        "metadata_ok": meta["timestamp_ms"] == pose["timestamp_ms"] == frame["timestamp_ms"]
                        and meta["motion_id"] == result["motion_id"] and meta["tracking"] == result["tracking"],
                    }


def continuity(client):
    for time, visibility in ((1000, 0.80), (1050, 0.24), (1100, 0.80)):
        frame = sample(True, time)
        frame["landmarks"][8]["visibility"] = visibility
        response = client.post(URL.format("march"), json={"frame": frame})
        response.raise_for_status()
        pose = response.json()["normalized_pose"]
        yield {"time": time, "left_visibility": visibility, "knees": pose["landmarks"][8:10]}


def duplicates(client):
    for reverse in (False, True):
        frame = sample(True)
        frame["landmarks"].append(dict(frame["landmarks"][8], x=0.18))
        if reverse:
            frame["landmarks"].reverse()
        response = client.post(URL.format("march"), json={"frame": frame})
        result = {"reverse": reverse, "http": response.status_code}
        if response.status_code == 200:
            result["output_x"] = response.json()["normalized_pose"]["landmarks"][9]["x"]
        yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai-dir", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--layout-only", action="store_true")
    args = parser.parse_args()
    ai = args.ai_dir.resolve(strict=True)
    sys.path.insert(0, str(ai))
    from app.api.v1 import gymnastics_shared
    from app.schemas.gymnastics import PoseFrameRequest

    assert Path(gymnastics_shared.__file__).resolve().is_relative_to(ai)
    report = {key: layout_sweep(gymnastics_shared, PoseFrameRequest, flag)
              for key, flag in (("plain", False), ("mirrored", True))}
    print(report)
    if not args.layout_only:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.v1.gymnastics import router

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        with TestClient(app) as client:
            report["api"] = list(api_cases(client))
            report["continuity"] = list(continuity(client))
            report["duplicates"] = list(duplicates(client))
        print("Incorrect mappings:", sum(not row["identity_ok"] for row in report["api"]))
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
