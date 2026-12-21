"""Regression coverage for real-time camera data, including gaps before resampling."""
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.taekwondo import router
from app.services.taekwondo import stgcn_taegeuk1 as scoring
from test_taegeuk1_stgcn_resources import _walking_inner_block_sequence, _walking_low_block_sequence

app = FastAPI()
app.include_router(router, prefix="/api/v1")
client = TestClient(app, raise_server_exceptions=False)
URL = "/api/v1/taekwondo/taegeuk1/analyze"
LOW = "앞서고 아래막기"
INNER = "앞서고 안막기"


def _camera(name=LOW, frames=30, moving=True):
    make = _walking_low_block_sequence if name == LOW else _walking_inner_block_sequence
    pose = make(scoring.load_taegeuk1_resources(), animated=moving)
    sequence = pose.transpose(1, 2, 0)[::60 // frames].copy()
    sequence[:, :, :2] = sequence[:, :, :2] * 0.2 + 0.5
    return sequence


def _post(sequence, name=LOW, threshold=80):
    response = client.post(URL, json={
        "session_id": "camera-check", "movement_name": name,
        "sequence": sequence.tolist() if isinstance(sequence, np.ndarray) else sequence,
        "input_normalized": False, "pass_threshold": threshold,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("frames", [30, 60])
@pytest.mark.parametrize("name", [LOW, INNER])
@pytest.mark.parametrize("moving", [False, True])
def test_hidden_arm_coordinates_do_not_affect_the_result(frames, name, moving):
    sequence = _camera(name, frames, moving)
    holes = np.linspace(0, frames - 1, frames * 3 // 10, dtype=int)
    arm = np.ix_(holes, [8, 10])
    sequence[arm] = 0
    missing = _post(sequence, name)
    assert missing["scoring_method"] != "insufficient_tracking"
    assert missing["passed"] is moving
    sequence[arm] = [0.92, 0.91, 0]
    assert _post(sequence, name) == missing
    sequence[arm] = [0, 0, 0.1]
    assert _post(sequence, name) == missing
    sequence[arm] = [0.92, 0.91, 2.0]
    assert _post(sequence, name) == missing


@pytest.mark.parametrize("problem", [
    "all_missing", "no_torso", "collapsed", "low_confidence", "too_few_frames",
    "arm_ever_visible_once", "missing_anchors_at_different_times",
    "flat_torso", "disjoint_joints", "high_confidence_out_of_range",
])
def test_insufficient_tracking_is_not_an_exercise_failure_or_a_pass(problem):
    seq = _camera()
    if problem == "all_missing":
        seq.fill(0)
    elif problem == "no_torso":
        seq[:, [6, 7, 16, 17], 2] = 0
    elif problem == "collapsed":
        seq[:, :, :2] = 0.5
    elif problem == "low_confidence":
        seq[:, :, 2] = 0.49
    elif problem == "too_few_frames":
        seq = seq[:3]
    elif problem == "arm_ever_visible_once":
        seq[1:, 10] = 0
    elif problem == "flat_torso":
        seq[:, [6, 7], :2] = seq[:, [16, 17], :2]
    elif problem == "disjoint_joints":
        seq[::2, 8] = 0
        seq[1::2, 10] = 0
    elif problem == "high_confidence_out_of_range":
        seq[:, :, 2] = 1.1
    else:
        seq[:15, 6] = 0
        seq[15:, 7] = 0
    result = _post(seq, threshold=0)
    assert result["scoring_method"] == "insufficient_tracking"
    assert result["session_id"] == "camera-check"
    assert result["passed"] is False
    assert result["score"] == 0
    assert result["worst_joint"] == result["weakest_body_part"] == ""
    assert "다시" in result["feedback_summary"]


@pytest.mark.parametrize(("missing", "should_score"), [(14, True), (15, True), (16, False)])
def test_coverage_uses_original_frames(missing, should_score):
    seq = _camera()
    seq[:missing, 8] = 0
    assert (_post(seq)["scoring_method"] != "insufficient_tracking") is should_score


@pytest.mark.parametrize("frames", [30, 60])
@pytest.mark.parametrize("name", [LOW, INNER])
def test_missing_prefix_does_not_consume_the_start_of_a_real_action(frames, name):
    seq = _camera(name, frames)
    seq[:frames * 3 // 10, [8, 10]] = 0
    assert _post(seq, name)["passed"] is True


@pytest.mark.parametrize("frames", [30, 60])
def test_camera_layouts_and_confidence_boundary(frames):
    seq = _camera(frames=frames)
    expected = _post(seq)
    assert expected["passed"] is True
    assert _post(seq.transpose(2, 0, 1)) == _post(seq[:, :, :2]) == expected
    seq[:, :, 2] = 0.5
    assert _post(seq)["scoring_method"] != "insufficient_tracking"


@pytest.mark.parametrize("bad", [None, np.nan, np.inf, -np.inf])
def test_non_finite_point_is_ignored_without_mutation(bad):
    seq = _camera()
    seq[12, 8, 0] = bad
    before = seq.copy()
    value = scoring.analyze_taegeuk1_sequence(seq, LOW, input_normalized=False)
    np.testing.assert_array_equal(seq, before)
    seq[12, 8] = 0
    missing = scoring.analyze_taegeuk1_sequence(seq, LOW, input_normalized=False)
    assert value == missing
    assert value.passed


@pytest.mark.parametrize("bad", [{"unexpected": 1}, 10 ** 400, "private-marker"])
def test_bad_numeric_values_return_a_stable_422(bad):
    seq = _camera().tolist()
    seq[0][0][0] = bad
    response = client.post(URL, json={"sequence": seq, "movement_name": LOW, "input_normalized": False})
    assert response.status_code == 422
    assert "private-marker" not in response.text


@pytest.mark.parametrize("bad", [[], [[], [], []], [[1, 2]], [1, 2, 3]])
def test_malformed_layout_returns_422(bad):
    response = client.post(URL, json={"sequence": bad, "movement_name": LOW, "input_normalized": False})
    assert response.status_code == 422


def test_invalid_normalized_point_does_not_reach_the_model():
    seq = scoring.load_taegeuk1_resources().prototypes[4].tolist()
    seq[0][0][0] = None
    response = client.post(URL, json={"sequence": seq, "movement_name": LOW})
    assert response.status_code == 422


def test_only_camera_input_can_treat_json_null_as_a_gap():
    data = _camera().tolist()
    data[10][10][0] = None
    result = _post(data)
    data[10][10] = [0, 0, 0]
    assert result == _post(data)


def test_missing_torso_points_do_not_move_the_normalization_center():
    seq = _camera()
    seq[::3, 16] = [0, 0, 0]
    first = _post(seq)
    assert first["passed"]
    seq[::3, 16] = [0.99, 0.99, 0]
    assert _post(seq) == first


def test_missing_coordinate_carries_no_prototype_weight():
    pose = _camera().transpose(2, 0, 1)
    changed = pose.copy()
    changed[:, 10, 10] = [0, 0, 0]
    distance, joint_errors = scoring._sequence_distance(changed, pose)
    assert distance == 0 and np.all(joint_errors == 0)


def test_missing_landmarks_are_absent_from_rule_frames():
    resources = scoring.load_taegeuk1_resources()
    pose = _camera().transpose(2, 0, 1)
    pose[:, :, 10] = 0
    for frame in scoring._target_rule_candidate_frames(pose, resources.keypoint_names):
        assert scoring.LEFT_WRIST not in frame.landmarks
