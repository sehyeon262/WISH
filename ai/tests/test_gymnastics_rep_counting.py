"""Exercise real TOP routes and return each response's progress to the next request."""

import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.gymnastics import router
from app.schemas.gymnastics import (
    DiagonalBodyPunchEvaluationRequest,
    DiagonalFacePunchEvaluationRequest,
    MarchEvaluationRequest,
)

app = FastAPI()
app.include_router(router, prefix="/api/v1")
client = TestClient(app)
PUNCHES = ["diagonal-body-punch", "diagonal-face-punch"]
SCHEMAS = {
    PUNCHES[0]: DiagonalBodyPunchEvaluationRequest,
    PUNCHES[1]: DiagonalFacePunchEvaluationRequest,
    "march": MarchEvaluationRequest,
}


def pose(left=0.0, right=0.0, *, reach=(0, 0), knees=(0, 0), lost=None, confidence=None):
    """Wrist height and reach in shoulder widths, knee angle in degrees."""
    points = []
    for i, (side, sign) in enumerate((("LEFT", -1), ("RIGHT", 1))):
        x = 0.5 + sign * 0.125
        wrist = x + sign * 0.25 * reach[i], 0.375 - 0.25 * (left, right)[i]
        knee = 0.5 + sign * 0.125 * math.tan(math.radians(knees[i])), 0.75
        for joint, (px, py) in {
            "SHOULDER": (x, 0.375), "WRIST": wrist, "ELBOW": (x, 0.46),
            "HIP": (x, 0.625), "KNEE": knee, "ANKLE": (x, 0.9),
        }.items():
            name = f"{side}_{joint}"
            if name == lost and confidence is None:
                continue
            points.append(dict(name=name, x=px, y=py, visibility=confidence if name == lost else 0.95))
    return points


def replay(motion, sequence, *, mirrored=False, target=5, **state):
    results = []
    for index, points in enumerate(sequence):
        frame = dict(timestamp_ms=index * 550, landmarks=points, mirrored=mirrored)
        response = client.post(f"/api/v1/gymnastics/{motion}/evaluate",
                               json=dict(state, target_steps=target, frame=frame))
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["replay_metadata"]["progress_count"] == result["step_count"]
        results.append(result)
        state = {key: result[key] for key in SCHEMAS[motion].model_fields if key in result}
        state["previous_state"] = result["state"]
    return results


def counts(results):
    return [item["step_count"] for item in results]


def strike(side, **kwargs):
    left = side == "left"
    return pose(0.5 if left else 0, 0 if left else 0.5,
                reach=(0.75, 0) if left else (0, 0.75), **kwargs)


@pytest.mark.parametrize("motion", PUNCHES)
@pytest.mark.parametrize("mirrored", [True, False])
@pytest.mark.parametrize("confidence", [None, 0.24])
def test_wrist_dropout_is_neither_a_punch_nor_a_return(motion, mirrored, confidence):
    held = strike("left")
    hidden = [pose(0.5, 0.5, reach=(0.75, 0.75), lost=f"{side}_WRIST", confidence=confidence)
              for side in ("LEFT", "RIGHT") * 3]
    results = replay(motion, [pose(), held, *hidden, held, strike("right")], mirrored=mirrored)
    assert counts(results) == [0, 1] + [1] * 7 + [2]
    for item in results[2:-2]:
        assert item["tracking"] == item["frame_label"] == "tracking_low"
        for key in ("step_count", "left_armed", "right_armed", "last_seen_side", "last_counted_side"):
            assert item[key] == results[1][key]


@pytest.mark.parametrize("motion", PUNCHES)
def test_missing_wrist_does_not_seed_or_advance_calibration(motion):
    results = replay(motion, [pose(lost="RIGHT_WRIST"), pose(), pose(lost="LEFT_WRIST"), pose()],
                     baseline_status="collecting", baseline_target_frames=2)
    assert [r["baseline_frames"] for r in results] == [0, 1, 1, 2]
    assert results[0]["baseline_left_wrist_forward"] is None
    assert results[-1]["baseline_status"] == "ready"
    assert counts(results) == [0] * 4


@pytest.mark.parametrize("motion", PUNCHES)
@pytest.mark.parametrize("mirrored", [True, False])
def test_holds_same_side_retries_and_alternation_respect_target(motion, mirrored):
    left, right = strike("left"), strike("right")
    results = replay(motion, [pose(), left, left, pose(), left, right, left, right, left, right],
                     mirrored=mirrored)
    assert counts(results) == [0, 1, 1, 1, 1, 2, 3, 4, 5, 5]
    assert results[-1]["state"] == "complete"


@pytest.mark.parametrize("motion", PUNCHES)
def test_confidence_at_cutoff_is_still_observed(motion):
    points = strike("left", lost="LEFT_WRIST", confidence=0.25)
    result = replay(motion, [pose(), points])[-1]
    assert result["step_count"] == 1 and result["tracking"] == "tracking_ok"


@pytest.mark.parametrize("mirrored", [True, False])
@pytest.mark.parametrize("height", [0.04, 0.06, 0.25])
def test_one_raised_hand_cannot_be_counted_again_by_lowering_the_other(mirrored, height):
    # Only the right hand returns. Equality at the hold floor is still a hold.
    points = [pose(), pose(0.25, 0), pose(height, 0.5), pose(0.25, 0)]
    results = replay(PUNCHES[1], points, mirrored=mirrored)
    assert counts(results) == [0, 1, 2, 2]
    assert results[-1]["frame_label"] == results[1]["frame_label"]


@pytest.mark.parametrize("mirrored", [False, True])
def test_face_punch_return_uses_height_even_with_arms_out(mirrored):
    left = pose(0.5, 0, reach=(0.75, 0.75))
    right = pose(0.0, 0.5, reach=(0.75, 0.75))
    assert counts(replay(PUNCHES[1], [pose(), left, right, left], mirrored=mirrored)) == [0, 1, 2, 3]


def test_feedback_hold_is_not_a_new_face_punch():
    results = replay(PUNCHES[1], [pose(0.0625, 0)], previous_state="idle", last_seen_side="left",
                     baseline_left_wrist_forward=0, baseline_right_wrist_forward=0,
                     baseline_stance_span=1, reference_hip_x=0.5, reference_hip_y=0.625, reference_scale=0.25)
    assert results[0]["state"] == "left_punch"
    assert results[0]["step_count"] == 0


@pytest.mark.parametrize("side", [0, 1])
def test_march_near_peak_is_one_step_until_a_real_return(side):
    steps = [pose(knees=(a, 0) if side == 0 else (0, a))
             for a in (0, 26, 24, 26, 23, 26, 15, 26, 26)]
    assert counts(replay("march", steps)) == [0, 1, 1, 1, 1, 1, 1, 2, 2]


def test_march_counts_rapid_alternation_even_without_wrists():
    steps = [pose(knees=knees, lost="RIGHT_WRIST") for knees in [(0, 0), (35, 0), (0, 35), (35, 0)]]
    assert counts(replay("march", steps)) == [0, 1, 2, 3]
