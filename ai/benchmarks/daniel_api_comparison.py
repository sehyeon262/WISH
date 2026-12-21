"""Compare two AI sources with identical inputs, in separate interpreters (see --help)."""

import argparse
import ast
import json
import logging
import subprocess
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

AI = Path(__file__).resolve().parents[1]


def structure(root):
    """Count physical lines and specific call sites, not execution frequency."""
    folder = root / "app/api/v1"
    files = ["gymnastics_daniel.py", "gymnastics_summary.py"]
    lines = {}
    sites = {}
    for filename in files:
        text = (folder / filename).read_text(encoding="utf-8")
        lines[filename] = len(text.splitlines())
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            call = ast.unparse(node.func)
            if call in (
                "normalizer.normalize", "build_feedback_tts_response",
                "to_motion_replay_pose_response", "_build_daniel_replay_metadata",
            ):
                sites.setdefault(call, []).append(f"{filename}:{node.lineno}")
    return {"lines": lines, "sites": sites}


def capture(root, destination):
    # Use this branch's fixtures for both runs, loading only the target's application.
    sys.path[:0] = [str(root), str(AI / "tests")]
    from test_gymnastics_daniel_contract import BASE, MOTIONS, app, client, frame
    from app.api.v1 import gymnastics_daniel

    assert Path(gymnastics_daniel.__file__).resolve().is_relative_to(root)
    logging.disable(logging.CRITICAL)
    schema = app.openapi()
    records = []

    def submit(route, case, body, status=200):
        response = client.post(BASE + route, json=body)
        assert response.status_code == status, (route, case, response.status_code, response.text)
        records.append({"path": route, "case": case, "request": body,
                        "status": response.status_code, "response": response.json()})
        return response.json()

    summary = {
        "started_at": "2026-05-01T10:00:00+09:00",
        "ended_at": "2026-05-01T10:00:10+09:00",
        "accuracy": 0.87,
        "state": "complete",
        "tracking": "tracking_ok",
        "representative_feedback": "천천히 움직여요",
    }
    for segment, motion, _ in MOTIONS:
        for integrated in (False, True):
            route = "/daniel" if integrated else "/" + segment
            fields = {"motion_id": motion} if integrated else {}
            evaluate = route + "/evaluate"
            state = {}
            for t in (0, 100, 200):
                result = submit(evaluate, f"{motion}/sequence-{t}", {
                    **fields, **state, "frame": frame(t), "target_hold_ms": 200,
                })
                assert result["motion_id"] == motion
                state = {
                    key: value for key, value in result.items()
                    if key.startswith(("reference_", "baseline_", "hold_", "displayed_",
                                       "candidate_", "representative_")) and key != "hold_completed"
                }
                state["previous_state"] = result["state"]

            low = frame()
            low["landmarks"] = [low["landmarks"][0]]
            low["landmarks"][0]["visibility"] = 0
            submit(evaluate, f"{motion}/lost", {**fields, "frame": low})
            mirrored = frame(350)
            mirrored["mirrored"] = True
            mirrored["landmarks"][2]["z"] = -0.13
            submit(evaluate, f"{motion}/mirrored", {
                **fields, "frame": mirrored, "baseline_left_wrist_forward": 0.3,
                "displayed_feedback_code": "TRACKING_LOW", "displayed_feedback_text": "이전 안내",
                "representative_feedback_totals": {"TRACKING_LOW": 4},
            })
            submit(evaluate, f"{motion}/empty", {
                **fields, "frame": {"timestamp_ms": 0, "landmarks": []},
            }, 422)
            submit(evaluate, f"{motion}/target", {**fields, "frame": frame(), "target_hold_ms": 0}, 422)
            for error, code in ((ValueError, 400), (RuntimeError, 500)):
                with patch.object(gymnastics_daniel.normalizer, "normalize",
                                  side_effect=error("synthetic-invalid-pose")):
                    submit(evaluate, f"{motion}/injected-{code}", {**fields, "frame": frame()}, code)
            end = {**fields, **summary, "hold_completed": True}
            submit(route + "/summary", f"{motion}/summary", end)
            submit(route + "/summary", f"{motion}/negative-duration",
                   {**end, "ended_at": "2026-05-01T09:59:59+09:00"}, 400)
            submit(route + "/summary", f"{motion}/accuracy", {**end, "accuracy": 1.5}, 422)

    submit("/daniel/evaluate", "unknown", {"motion_id": "unknown", "frame": frame()}, 422)
    submit("/daniel/summary", "unknown", {**summary, "motion_id": "unknown", "hold_completed": True}, 422)
    for motion in ("march", "side-step", "diagonal-body-punch", "diagonal-face-punch", "squat"):
        submit(f"/{motion}/evaluate", "control", {"frame": frame()})
    submit("/normalize", "control", frame())
    submit("/march/summary", "control", {**summary, "step_count": 3})
    assert {BASE + r["path"] for r in records} == set(schema["paths"])
    destination.write_text(json.dumps(
        {"metrics": structure(root), "openapi": schema, "records": records},
        ensure_ascii=False, sort_keys=True, allow_nan=False,
    ), encoding="utf-8")


def compare(before, after):
    assert before["openapi"] == after["openapi"], "Gymnastics OpenAPI changed"
    for old, new in zip(before["records"], after["records"], strict=True):
        assert old == new, (old["path"], old["case"])
    records = after["records"]
    return {
        "paths": len(after["openapi"]["paths"]),
        "responses": len(records),
        "status": dict(Counter(r["status"] for r in records)),
        "before": before["metrics"], "after": after["metrics"],
    }


def main():
    if not __debug__:
        raise SystemExit("Validation needs assertions. Disable -O and PYTHONOPTIMIZE.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ai", type=Path, required=True, help="reference ai/ directory")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--capture", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.capture:
        capture(args.baseline_ai.resolve(), args.output)
        return
    if args.baseline_ai.resolve() == AI or not (args.baseline_ai / "app/api/v1/gymnastics_daniel.py").is_file():
        parser.error("Use a separate reference ai/ directory containing gymnastics_daniel.py.")
    args.output.mkdir(parents=True, exist_ok=True)
    snapshots = []
    for label, root in (("before", args.baseline_ai), ("after", AI)):
        path = args.output / f"{label}.json"
        subprocess.run([sys.executable, "-B", __file__, "--capture", "--baseline-ai", str(root),
                        "--output", str(path)], check=True)
        snapshots.append(json.loads(path.read_text(encoding="utf-8")))
    summary = json.dumps(compare(*snapshots), indent=2)
    (args.output / "summary.json").write_text(summary, encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
