"""Check identity, not just the length of normalized_pose.landmarks."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.gymnastics import router
from app.schemas.gymnastics import PoseFrameRequest
from app.services.gymnastics.normalization.pose_normalizer import PoseNormalizer

app = FastAPI()
app.include_router(router, prefix="/api/v1")
client = TestClient(app)
ROOT = "/api/v1/gymnastics"
NORMALIZER = PoseNormalizer(min_confidence=0.25)
PAIRS = [
    ("LEFT_SHOULDER", "RIGHT_SHOULDER"),
    ("LEFT_ELBOW", "RIGHT_ELBOW"),
    ("LEFT_WRIST", "RIGHT_WRIST"),
    ("LEFT_HIP", "RIGHT_HIP"),
    ("LEFT_KNEE", "RIGHT_KNEE"),
    ("LEFT_ANKLE", "RIGHT_ANKLE"),
]
NAMES = [name for pair in PAIRS for name in pair]


def frame(mirrored=True):
    points = [
        dict(name=name, x=0.3 if i % 2 == 0 else 0.7, y=0.2 + 0.05 * i, z=0.01 * i, visibility=0.6 + 0.02 * i)
        for i, name in enumerate(NAMES)
    ]
    return {"timestamp_ms": 1200, "mirrored": mirrored, "landmarks": points}


@pytest.mark.parametrize("absent", range(12), ids=NAMES)
@pytest.mark.parametrize("cause", ["omitted", "low_confidence"])
def test_mirror_does_not_move_the_surviving_point_when_its_partner_disappears(absent, cause):
    source = frame()
    survivor = source["landmarks"][absent ^ 1]
    if cause == "omitted":
        source["landmarks"].pop(absent)
    else:
        source["landmarks"][absent]["visibility"] = 0.24

    response = client.post(f"{ROOT}/march/evaluate", json={"frame": source})
    assert response.status_code == 200
    result = response.json()
    pose = result["normalized_pose"]
    assert result["replay_metadata"]["timestamp_ms"] == pose["timestamp_ms"] == 1200
    slots = pose["landmarks"]
    assert [point["name"] for point in slots] == NAMES
    assert slots[absent ^ 1] == dict(name=survivor["name"], x=None, y=None, z=None, confidence=0)
    point = slots[absent]
    scale, center = pose["scale_reference"], pose["hip_center"]
    assert point["confidence"] == survivor["visibility"]
    assert point["x"] == pytest.approx((1 - survivor["x"] - center["x"]) / scale)
    assert point["y"] == pytest.approx((survivor["y"] - center["y"]) / scale)
    assert point["z"] == pytest.approx(survivor["z"] / scale)


@pytest.mark.parametrize("mirrored", [True, False])
def test_order_and_optional_coordinates_do_not_affect_identity(mirrored):
    data = frame(mirrored)
    data["landmarks"].pop(8)
    data["landmarks"].append(dict(name="NOSE", x=0.41, y=0.2))
    req = PoseFrameRequest(**data)
    original = req.model_dump()
    result = NORMALIZER.normalize(req)
    assert req.model_dump() == original
    data["landmarks"].reverse()
    assert result == NORMALIZER.normalize(PoseFrameRequest(**data))
    assert all(name == point.name for name, point in result.landmarks.items())
    assert ("LEFT_KNEE" if mirrored else "RIGHT_KNEE") in result.landmarks
    nose = result.landmarks["NOSE"]
    assert nose.z is None and nose.confidence is None
    assert nose.x == pytest.approx(((0.59 if mirrored else 0.41) - 0.5) / result.scale_reference)


@pytest.mark.parametrize("path", ["march", "daniel-forward-press"])
@pytest.mark.parametrize("mirrored", [True, False])
def test_knee_stays_in_the_same_slot_across_three_frames(path, mirrored):
    for timestamp, visibility in enumerate((0.25, 0.24, 0.25), start=1100):
        data = frame(mirrored)
        data["timestamp_ms"] = timestamp
        data["landmarks"][8]["visibility"] = visibility
        response = client.post(f"{ROOT}/{path}/evaluate", json={"frame": data})
        assert response.status_code == 200
        pose = response.json()["normalized_pose"]
        assert pose["timestamp_ms"] == timestamp
        slots = pose["landmarks"]
        assert slots[8 if mirrored else 9]["confidence"] == data["landmarks"][9]["visibility"]
        assert slots[9 if mirrored else 8]["confidence"] == (0 if visibility < 0.25 else visibility)


@pytest.mark.parametrize("path", ["normalize", "march/evaluate", "daniel-forward-press/evaluate"])
@pytest.mark.parametrize("reverse", [True, False])
def test_duplicate_joint_names_are_rejected_in_either_order(path, reverse):
    data = frame()
    data["landmarks"].append(dict(data["landmarks"][8], x=0.9))
    if reverse:
        data["landmarks"].reverse()
    payload = data if path == "normalize" else {"frame": data}
    response = client.post(f"{ROOT}/{path}", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "landmarks"


def test_normalize_remains_sparse_and_keeps_central_points():
    response = client.post(f"{ROOT}/normalize", json={
        "timestamp_ms": 0,
        "landmarks": [dict(name="NOSE", x=0.4, y=0.2), dict(name="LEFT_WRIST", x=0.2, y=0.5)],
    })
    assert response.status_code == 200
    assert [p["name"] for p in response.json()["landmarks"]] == ["NOSE", "RIGHT_WRIST"]
