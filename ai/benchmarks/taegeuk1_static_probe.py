"""Offline API replay. From ai/: python benchmarks/taegeuk1_static_probe.py --out scores.csv

To compare a checkout, pass --ai-dir /path/to/checkout/ai in a new process.
Compare input_sha256 before comparing scores. Rows are synthetic, not user videos.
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
VIEWS = {
    # Total horizontal and vertical displacement, scale change, roll in degrees.
    "fixed": (0, 0, 0, 0),
    "right": (0.04, 0, 0, 0),
    "down": (0, 0.04, 0, 0),
    "up": (0, -0.04, 0, 0),
    "diagonal": (0.04, 0.04, 0, 0),
    "zoom": (0, 0, 0.4, 0),
    "roll": (0, 0, 0, 10),
}


def camera_input(pose, view):
    dx, dy, zoom, roll = VIEWS[view]
    result = pose.transpose(1, 2, 0).copy()
    t = np.linspace(-0.5, 0.5, len(result))[:, None]
    angle = np.deg2rad(t * roll)
    x, y = pose[:2] * 0.2 * (1 + zoom * t)
    result[:, :, 0] = 0.5 + t * dx + np.cos(angle) * x - np.sin(angle) * y
    result[:, :, 1] = 0.5 + t * dy + np.sin(angle) * x + np.cos(angle) * y
    return result


def examples(resources, fixtures):
    for name, pose in zip(resources.class_names, resources.prototypes):
        yield "reference", name, "full", pose, True
        if name == "기본준비":
            yield "ready_control", name, "last", np.repeat(pose[:, -1:], 60, axis=1), True
            continue
        for frame in (0, 30, 59):
            frozen = np.repeat(pose[:, frame:frame + 1], 60, axis=1)
            yield "frozen", name, f"frame_{frame}", frozen, True

    rng = np.random.default_rng(20261221)
    for name, make in (
        ("앞서고 아래막기", fixtures._walking_low_block_sequence),
        ("앞서고 안막기", fixtures._walking_inner_block_sequence),
    ):
        still = make(resources, animated=False)
        animated = make(resources, animated=True)
        knee = still.copy()
        knee[0, :, fixtures._keypoint_index(resources, fixtures.LEFT_KNEE)] += (
            0.35 * np.sin(np.linspace(0, np.pi, 60))
        )
        # Same start and finish over the entire clip, rather than the middle 55%.
        t = np.linspace(0, 1, 60)[:, None]
        gradual = animated[:, :1] + (animated[:, -1:] - animated[:, :1]) * t
        for group, pose in (("still", still), ("knee", knee), ("moving", animated), ("gradual", gradual)):
            for view in VIEWS:
                yield group, name, view, camera_input(pose, view), False

        # Stress cases are reported separately from the main comparison.
        jump = np.repeat(animated[:, [0, -1]], 30, axis=1)
        for frames in (60, 30):
            stride = 60 // frames
            yield "cut", name, str(frames), camera_input(jump, "fixed")[::stride], False
            noise = rng.uniform(-1, 1, size=(frames, 29, 2))
            for amplitude in (0.002, 0.004, 0.008, 0.016):
                for group, pose in (("noisy_still", still), ("noisy_moving", animated)):
                    noisy = camera_input(pose, "diagonal")[::stride].copy()
                    noisy[:, :, :2] += noise * amplitude
                    yield group, name, f"{frames}_{amplitude}", noisy, False
        for anchor in (fixtures.LEFT_SHOULDER, fixtures.RIGHT_SHOULDER, fixtures.LEFT_HIP, fixtures.RIGHT_HIP):
            drift = camera_input(still, "diagonal")
            drift[:, fixtures._keypoint_index(resources, anchor), 0] += np.linspace(-0.02, 0.02, 60)
            yield "anchor_drift", name, anchor, drift, False
        drift = camera_input(still, "diagonal")
        for shoulder in (fixtures.LEFT_SHOULDER, fixtures.RIGHT_SHOULDER):
            drift[:, fixtures._keypoint_index(resources, shoulder), 0] += np.linspace(-0.02, 0.02, 60)
        yield "paired_drift", name, "both_shoulders", drift, False


def replay(client, resources, fixtures):
    for group, target, variant, sequence, normalized in examples(resources, fixtures):
        payload = {"movement_name": target, "sequence": sequence.tolist()}
        if not normalized:
            payload.update(input_normalized=False, pass_threshold=80.0)
        body = json.dumps(payload, allow_nan=False).encode()
        response = client.post(URL, content=body, headers={"Content-Type": "application/json"})
        response.raise_for_status()
        data = response.json()
        assert data["target_movement_name"] == target and data["pass_threshold"] == 80
        yield {
            "group": group, "target": target, "variant": variant,
            "path": "default" if normalized else "camera",
            "input_sha256": hashlib.sha256(body).hexdigest(), "http": response.status_code,
            "score": data["score"], "threshold": data["pass_threshold"],
            "passed": data["passed"], "method": data["scoring_method"],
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
    with TestClient(app) as client:
        rows = list(replay(client, scoring.load_taegeuk1_resources(), fixtures))
    with args.out.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for group, count in Counter(row["group"] for row in rows).items():
        passed = sum(row["passed"] for row in rows if row["group"] == group)
        print(f"{group}: {passed}/{count} passed")


if __name__ == "__main__":
    main()
