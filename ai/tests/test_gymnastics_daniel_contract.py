"""HTTP contract shared by the five game endpoints and the Daniel debug endpoint."""

from types import SimpleNamespace
from typing import get_args

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import gymnastics, gymnastics_daniel
from app.schemas.gymnastics.daniel import DanielStretchMotionId


# Independent of the server registry. In particular, left/right use a different word order.
MOTIONS = [
    ("daniel-forward-press", "daniel_forward_press", "wrist_forward"),
    ("daniel-forward-bend", "daniel_forward_bend", "forward_bend_angle"),
    ("daniel-upward-press", "daniel_upward_press", "wrist_height_balance"),
    ("daniel-left-side-bend", "daniel_side_bend_left", "torso_tilt"),
    ("daniel-right-side-bend", "daniel_side_bend_right", "torso_tilt"),
]
BASE = "/api/v1/gymnastics"
app = FastAPI()
app.include_router(gymnastics.router, prefix="/api/v1")
client = TestClient(app)


def frame(timestamp_ms: int = 0) -> dict:
    landmarks = []
    for side, x in (("LEFT", 0.4), ("RIGHT", 0.6)):
        for joint, y in (
            ("SHOULDER", 0.32), ("ELBOW", 0.22), ("WRIST", 0.12),
            ("HIP", 0.60), ("KNEE", 0.75), ("ANKLE", 0.90),
        ):
            landmarks.append(
                {"name": f"{side}_{joint}", "x": x, "y": y, "z": 0.0, "visibility": 0.95}
            )
    return {"timestamp_ms": timestamp_ms, "landmarks": landmarks, "mirrored": False}


def both(segment: str, motion_id: str, operation: str, payload: dict, status: int):
    individual = client.post(f"{BASE}/{segment}/{operation}", json=payload)
    integrated = client.post(f"{BASE}/daniel/{operation}", json={**payload, "motion_id": motion_id})
    assert individual.status_code == integrated.status_code == status
    return individual.json(), integrated.json()


@pytest.mark.parametrize("segment,motion_id,feature", MOTIONS)
def test_evaluation_and_summary_round_trip(segment, motion_id, feature):
    previous = {}
    for timestamp in (0, 100, 200):
        payload = {"frame": frame(timestamp), "target_hold_ms": 200, **previous}
        result, combined = both(segment, motion_id, "evaluate", payload, 200)
        assert result["motion_id"] == motion_id
        assert result["hold_duration_ms"] == timestamp
        assert result["hold_completed"] == (timestamp == 200)
        assert result["replay_metadata"]["timestamp_ms"] == timestamp
        assert result["replay_metadata"]["motion_id"] == motion_id
        assert len(result["normalized_pose"]["landmarks"]) == 12
        assert feature in result["features"]
        assert not any(key.startswith("raw_") for key in result["features"])
        assert combined == {
            "baseline_left_wrist_forward": None,
            "baseline_right_wrist_forward": None,
            **result,
            "motion_name": combined["motion_name"],
        }
        previous = {
            key: value for key, value in result.items()
            if key.startswith(("reference_", "baseline_", "hold_", "displayed_",
                               "candidate_", "representative_")) and key != "hold_completed"
        }
        previous["previous_state"] = result["state"]

    summary, integrated = both(segment, motion_id, "summary", {
        "started_at": "2026-05-01T10:00:00+09:00",
        "ended_at": "2026-05-01T10:00:01+09:00",
        "hold_completed": result["hold_completed"],
        "accuracy": result["accuracy"],
        "state": result["state"],
        "tracking": result["tracking"],
    }, 200)
    assert summary == integrated
    assert summary["motionId"] == motion_id
    assert summary["motionName"] == combined["motion_name"]
    assert summary["holdCompleted"] is True


@pytest.mark.parametrize("segment,motion_id,feature", MOTIONS)
def test_low_visibility_and_missing_joint_preserve_replay(segment, motion_id, feature):
    pose = frame()
    pose["landmarks"] = [pose["landmarks"][0]]
    pose["landmarks"][0]["visibility"] = 0.01
    result, combined = both(segment, motion_id, "evaluate", {"frame": pose}, 200)
    for response in (result, combined):
        assert response["tracking"] == "tracking_low"
        assert response["frame_label"] == "tracking_low"
        assert response["replay_metadata"]["tracking"] == "tracking_low"
        joints = response["normalized_pose"]["landmarks"]
        assert len(joints) == 12
        assert all(j["x"] is None and j["confidence"] == 0.0 for j in joints)
        assert feature in response["features"]


@pytest.mark.parametrize("segment,motion_id,_feature", MOTIONS)
@pytest.mark.parametrize("error,status", [(ValueError, 400), (RuntimeError, 500)])
def test_error_contract_for_both_entry_points(monkeypatch, segment, motion_id, _feature, error, status):
    def fail(_frame):
        raise error("synthetic-invalid-pose")

    monkeypatch.setattr(gymnastics_daniel.normalizer, "normalize", fail)
    direct, combined = both(segment, motion_id, "evaluate", {"frame": frame()}, status)
    if status == 500:
        expected = f"Failed to evaluate {segment} motion"
    elif motion_id == "daniel_forward_press":
        expected = "synthetic-invalid-pose"
    else:
        expected = f"Invalid {segment} evaluation request"
    assert direct == combined == {"detail": expected}


@pytest.mark.parametrize("operation", ["evaluate", "summary"])
def test_unknown_motion_is_a_schema_error(operation):
    response = client.post(f"{BASE}/daniel/{operation}", json={"motion_id": "not-a-motion"})
    assert response.status_code == 422
    assert any(item["loc"] == ["body", "motion_id"] for item in response.json()["detail"])


def test_motion_list_covers_schema_and_both_operations():
    assert {motion_id for _, motion_id, _ in MOTIONS} == set(get_args(DanielStretchMotionId))
    expected = {
        f"{BASE}/{segment}/{operation}"
        for segment in ["daniel", *(item[0] for item in MOTIONS)]
        for operation in ("evaluate", "summary")
    }
    paths = [route.path for route in app.routes if route.path.startswith(f"{BASE}/daniel")]
    assert sorted(paths) == sorted(expected)


def test_bad_server_features_are_not_reported_as_invalid_client_input(monkeypatch):
    monkeypatch.setattr(
        gymnastics_daniel, "extract_daniel_forward_press_features", lambda *a, **kw: SimpleNamespace()
    )
    with TestClient(app, raise_server_exceptions=False) as no_raise:
        response = no_raise.post(f"{BASE}/daniel-forward-press/evaluate", json={"frame": frame()})
    assert response.status_code == 500
