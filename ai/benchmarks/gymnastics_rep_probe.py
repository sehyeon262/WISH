"""Compare TOP rep counters with identical synthetic inputs on local AI snapshots.

From ai/: python benchmarks/gymnastics_rep_probe.py --out after.json
Add --ai-dir /other/ai in a separate process to replay against another checkout.
"""

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

# Fields returned to the API by GymnasticsPlayScene for TOP. Carry progress
# forward separately for each run. Never inject an expected count into a frame.
CARRY = (
    "step_count", "last_counted_side", "last_seen_side", "left_armed", "right_armed",
    "reference_hip_x", "reference_hip_y", "reference_scale",
    "baseline_left_wrist_forward", "baseline_right_wrist_forward", "baseline_stance_span",
    "displayed_feedback_code", "displayed_feedback_text", "displayed_feedback_frames",
    "candidate_feedback_code", "candidate_feedback_text", "candidate_feedback_streak",
    "representative_feedback_totals", "representative_feedback_code",
    "representative_feedback_text", "representative_feedback_frames",
)


def scenarios():
    # Each entry supplies a name, the input sequence, and the 1-based frames
    # expected to count after warmup. A separate stress group models ambiguity.
    for motion in ("diagonal-face-punch", "diagonal-body-punch"):
        for name, sequence, events in (
            ("hold", "LLLLLLLL", (1,)),
            ("same_side_retry", "LNLNL", (1,)),
            ("full_return", "LNRNLNRNL", (1, 3, 5, 7, 9)),
            ("alternating", "LRLRLRL", (1, 2, 3, 4, 5)),
            ("no_return", "ABABAB", (1, 2)),
            ("wrist_omitted", "XYXYXY", ()),
            ("low_confidence", "UVUVUV", ()),
            ("resume", "LUVUVLR", (1, 7)),
            ("at_cutoff", "CDCD", (1, 2, 3, 4)),
        ):
            yield motion, "contract", name, sequence, events
        # The opposite punch occurred entirely during the loss of the other
        # wrist. The intended event cannot be verified from a pair of readings.
        yield motion, "limit", "punch_during_loss", "LZN", (1, 2)
    yield "diagonal-face-punch", "contract", "wide_return", "EFEFE", (1, 2, 3, 4, 5)
    for name, angles, events in (
        ("hold", [32] * 8, (1,)),
        ("jitter", [26, 24, 26, 24, 26, 24, 26], (1,)),
        ("full_return", [35, 0, 35, 0, 35, 0, 35], (1, 3, 5, 7)),
        ("short_return", [35, 21, 35, 21, 35], (1, 3, 5)),
        ("alternating", [35, -35, 35, -35, 35, -35], (1, 2, 3, 4, 5)),
    ):
        yield "march", "contract", name, angles, events
    yield "march", "limit", "shallow_return", [35, 23, 35, 23, 35, 23, 35], (1, 3, 5, 7)


def frame(motion, symbol, mirrored, reverse, timestamp):
    """Positive knee angle selects the first side. Reverse swaps the lead limb."""
    points = []
    for i, prefix in enumerate(("LEFT", "RIGHT")):
        first = (i == 0) != reverse
        sign = -1 if i == 0 else 1
        x = 0.5 + sign * 0.125
        visibility, reach, height, angle = 0.95, 0, 0, 0
        if motion == "march":
            angle = abs(symbol) if first == (symbol > 0) else 0
        else:
            active = symbol in ("LXUACE" if first else "RYVBDF")
            if symbol in "AB":
                # Both hands stay raised or extended. Only their lead changes.
                height = 0.4 if active else 0.2
                if motion == "diagonal-body-punch":
                    reach = 0.875 if active else 0.625
            elif symbol in "XYUV":
                # Identical coordinates throughout. Only visibility changes.
                height, reach = 0.4, 0.75
                if not active:
                    visibility = None if symbol in "XY" else 0.24
            elif symbol == "Z":
                if first:
                    visibility = 0.24
                else:
                    height, reach = 0.4, 0.75
            else:
                if active:
                    height, reach = 0.4, 0.75
                    if symbol in "CD":
                        visibility = 0.25
                if symbol in "EF":
                    reach = 0.75
        knee_x = 0.5 + sign * 0.125 * math.tan(math.radians(angle))
        wrist = (x + sign * 0.25 * reach, 0.375 - 0.25 * height)
        for name, (px, py) in {
            "SHOULDER": (x, 0.375), "ELBOW": (x, 0.46), "WRIST": wrist,
            "HIP": (x, 0.625), "KNEE": (knee_x, 0.75), "ANKLE": (x, 0.9),
        }.items():
            if name == "WRIST" and visibility is None:
                continue
            points.append(dict(name=f"{prefix}_{name}", x=px, y=py, z=0.0,
                               visibility=visibility if name == "WRIST" else 0.95))
    return dict(timestamp_ms=timestamp, landmarks=points, mirrored=mirrored)


def run(client, scenario, mirrored, reverse, interval):
    motion, group, name, sequence, events = scenario
    url = f"/api/v1/gymnastics/{motion}/evaluate"
    symbols = [0 if motion == "march" else "N"] * 3 + list(sequence)
    frames = [frame(motion, s, mirrored, reverse, interval * i) for i, s in enumerate(symbols)]
    expected = [sum(event <= i - 2 for event in events) for i in range(len(frames))]
    state = {"previous_state": "idle", "step_count": 0}
    counts, tracking = [], []
    for source in frames:
        response = client.post(url, json={**state, "frame": source, "target_steps": 5})
        response.raise_for_status()
        data = response.json()
        count = data["step_count"]
        assert response.status_code == 200 and state["step_count"] <= count <= min(state["step_count"] + 1, 5)
        assert data["replay_metadata"]["progress_count"] == count
        counts.append(count)
        tracking.append(data["tracking"])
        state = {key: data[key] for key in CARRY if key in data}
        state["previous_state"] = data["state"]
    return dict(
        motion=motion, group=group, case=name, mirrored=mirrored, reverse=reverse, interval_ms=interval,
        frames_sha256=hashlib.sha256(json.dumps(frames, sort_keys=True).encode()).hexdigest(),
        expected=expected, counts=counts, tracking=tracking,
        trace_matches=counts == expected, final_delta=counts[-1] - expected[-1],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai-dir", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    ai = args.ai_dir.resolve(strict=True)
    sys.path.insert(0, str(ai))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v1 import gymnastics

    assert Path(gymnastics.__file__).resolve().is_relative_to(ai)
    app = FastAPI()
    app.include_router(gymnastics.router, prefix="/api/v1")
    with TestClient(app) as client:
        rows = [run(client, scenario, mirror, reverse, interval)
                for scenario in scenarios() for mirror in (False, True)
                for reverse in (False, True) for interval in (550, 150)]
    for group in ("contract", "limit"):
        sample = [r for r in rows if r["group"] == group]
        print(group, len(sample), "traces,", sum(len(r["counts"]) for r in sample), "frames,",
              sum(not r["trace_matches"] for r in sample), "unexpected traces,",
              sum(abs(r["final_delta"]) for r in sample), "total absolute count error")
    args.out.write_text(json.dumps(rows, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
