"""Replay synthetic camera gaps against the real Taegeuk 1 API, without a live server.

From ai/: python benchmarks/taegeuk1_camera_probe.py --out camera.csv
For another revision, use a new process with --ai-dir /path/to/checkout/ai.
Compare input_sha256 across revisions. Within one run, compare spread_zero and
spread_offset for the same target, frames, motion and gap_pct.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

AI_DIR = Path(__file__).resolve().parents[1]
URL = "/api/v1/taekwondo/taegeuk1/analyze"


def camera_cases(pose, arm, torso, moving):
    frames = len(pose)
    yield "fixed", 0, "score", pose
    for percent in (10, 30, 50, 70, 100):
        # Only the left arm differs between the two fixture motions.
        if moving and percent == 100:
            continue
        count = frames * percent // 100
        spread = np.linspace(0, frames - 1, count, dtype=int)
        expected = "score" if percent <= 50 else "insufficient_tracking"
        # With 100% missing, dropping the prefix is identical to dropping all spread frames.
        if percent < 100:
            prefix = pose.copy()
            prefix[:count, arm] = 0
            yield "prefix_zero", percent, expected, prefix
        for group, point in (("spread_zero", (0, 0, 0)), ("spread_offset", (0.92, 0.91, 0))):
            sample = pose.copy()
            sample[np.ix_(spread, arm)] = point
            yield group, percent, expected, sample

    if not moving:  # All zeros erase the distinction between poses.
        yield "all_zero", 100, "insufficient_tracking", np.zeros_like(pose)
    hidden = pose.copy()
    hidden[:, torso, 2] = 0
    yield "torso_zero", 100, "insufficient_tracking", hidden
    low = pose.copy()
    low[:, :, 2] = 0.1
    yield "low_confidence", 100, "insufficient_tracking", low
    partial = pose.tolist()
    partial[frames // 2][arm[1]][0] = None
    yield "null_x", None, "score", partial


def examples(resources, fixtures):
    def indexes(*names):
        return [fixtures._keypoint_index(resources, name) for name in names]

    arm = indexes(fixtures.LEFT_ELBOW, fixtures.LEFT_WRIST)
    torso = indexes(fixtures.LEFT_SHOULDER, fixtures.RIGHT_SHOULDER, fixtures.LEFT_HIP, fixtures.RIGHT_HIP)
    actions = (
        ("앞서고 아래막기", fixtures._walking_low_block_sequence),
        ("앞서고 안막기", fixtures._walking_inner_block_sequence),
    )
    for target, make in actions:
        for frames in (30, 60):
            for moving in (False, True):
                pose = make(resources, animated=moving).transpose(1, 2, 0)[::60 // frames].copy()
                pose[:, :, :2] = pose[:, :, :2] * 0.2 + 0.5
                for group, gap, expected, sample in camera_cases(pose, arm, torso, moving):
                    motion = "moving" if moving else "still"
                    if group == "all_zero" or (group.startswith("spread_") and gap == 100):
                        motion = "none"
                    yield group, target, frames, motion, gap, expected, sample

    target, make = actions[0]
    yield "empty", target, 0, "none", None, "reject", []
    for group, value in (("dict_point", {}), ("huge_int", 10**400), ("text", "invalid")):
        pose = make(resources, animated=True).transpose(1, 2, 0)[::2].copy()
        pose[:, :, :2] = pose[:, :, :2] * 0.2 + 0.5
        data = pose.tolist()
        if group == "dict_point":
            data[0][arm[1]] = value
        else:
            data[0][arm[1]][0] = value
        yield group, target, len(data), "moving", None, "reject", data

    for target, pose in zip(resources.class_names, resources.prototypes):
        yield "reference", target, pose.shape[1], "reference", 0, "score", pose


def replay(client, resources, fixtures):
    for group, target, frames, motion, gap, expected, sample in examples(resources, fixtures):
        sequence = sample.tolist() if isinstance(sample, np.ndarray) else sample
        payload = {"movement_name": target, "sequence": sequence}
        if group != "reference":
            payload.update(input_normalized=False, pass_threshold=80.0)
        body = json.dumps(payload, allow_nan=False).encode()
        response = client.post(URL, content=body, headers={"Content-Type": "application/json"})
        data = response.json() if response.status_code == 200 else {}
        if response.status_code == 200:
            assert data["target_movement_name"] == target and data["pass_threshold"] == 80
        yield {
            "group": group, "target": target, "frames": frames, "motion": motion, "gap_pct": gap,
            "path": "default" if group == "reference" else "camera", "expected": expected,
            "input_sha256": hashlib.sha256(body).hexdigest(), "http": response.status_code,
            "score": data.get("score"), "passed": data.get("passed"),
            "method": data.get("scoring_method"), "worst_joint": data.get("worst_joint"),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai-dir", type=Path, default=AI_DIR)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    ai = args.ai_dir.resolve(strict=True)
    sys.path[:0] = [str(ai), str(ai / "tests")]
    import test_taegeuk1_stgcn_resources as fixtures
    from app.api.v1.taekwondo import router
    from app.services.taekwondo import stgcn_taegeuk1 as scoring

    assert Path(scoring.__file__).resolve().is_relative_to(ai)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    with TestClient(app, raise_server_exceptions=False) as client:
        rows = list(replay(client, scoring.load_taegeuk1_resources(), fixtures))
    assert len(rows) == len({row["input_sha256"] for row in rows})
    with args.out.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(len(rows), "distinct inputs")
    print("HTTP responses", dict(Counter(row["http"] for row in rows)))
    print("Insufficient tracking", sum(row["method"] == "insufficient_tracking" for row in rows))


if __name__ == "__main__":
    main()
