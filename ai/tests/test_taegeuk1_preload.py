"""태극 1장 준비 단계와 실제 카메라 경로, 동시 첫 로드를 검증한다."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import numpy as np
import pytest
import torch
from fastapi.testclient import TestClient

from app.core.config import Settings, settings
from app.main import create_app
from app.models.taegeuk1 import loader
from app.services.taekwondo import stgcn_taegeuk1 as camera
from app.services.taekwondo.scoring import resources


@pytest.fixture(autouse=True)
def isolate():
    cached = (loader.get_model, camera.load_taegeuk1_resources, camera.load_stgcn_model)
    for func in cached:
        func.cache_clear()
    yield
    for func in cached:
        func.cache_clear()


def test_score_preload_defaults_to_enabled(monkeypatch):
    monkeypatch.delenv("TAEKWONDO_SCORE_PRELOAD", raising=False)
    assert Settings(_env_file=None).taekwondo_score_preload is True


@pytest.mark.parametrize("enabled,failed", [
    (False, None), (True, None), (True, "models"), (True, "stats"), (True, "camera"),
])
def test_startup_prepares_assets_independently(monkeypatch, enabled, failed):
    monkeypatch.setattr(settings, "taekwondo_score_preload", enabled)
    calls = {}
    for name, module, function in [
        ("models", loader, "load_all_models"),
        ("stats", resources, "preload_resources"),
        ("camera", camera, "load_taegeuk1_resources"),
    ]:
        calls[name] = Mock(return_value={}, side_effect=OSError(name) if name == failed else None)
        monkeypatch.setattr(module, function, calls[name])
    stgcn = Mock()
    monkeypatch.setattr(camera, "load_stgcn_model", stgcn)
    with TestClient(create_app()):
        assert calls["models"].call_count == calls["stats"].call_count == int(enabled)
        calls["camera"].assert_called_once_with()
        stgcn.assert_not_called()


def test_camera_retries_failed_preload_and_skips_stgcn(monkeypatch):
    monkeypatch.setattr(settings, "taekwondo_score_preload", False)
    # 요청 생성 과정에서 검사하려는 캐시를 미리 채우지 않는다.
    with np.load(camera.PROTOTYPES_PATH, allow_pickle=True) as data:
        payload = {
            "movement_name": str(data["class_names"][4]),
            "sequence": data["prototypes"][4].tolist(),
            "input_normalized": False,
        }
    read = np.load
    attempts = []

    def fail_once(path, *args, **kwargs):
        if path == camera.PROTOTYPES_PATH:
            attempts.append(path)
            if len(attempts) == 1:
                raise FileNotFoundError("temporary missing prototype")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(np, "load", fail_once)
    stgcn = Mock()
    monkeypatch.setattr(camera, "load_stgcn_model", stgcn)
    with TestClient(create_app()) as client:
        assert len(attempts) == 1
        assert camera.load_taegeuk1_resources.cache_info().currsize == 0
        for _ in range(2):
            response = client.post("/api/v1/taekwondo/taegeuk1/analyze", json=payload)
            assert response.status_code == 200, response.text
            assert response.json()["target_movement_name"] == payload["movement_name"]
        assert len(attempts) == 2
        stgcn.assert_not_called()


@pytest.mark.parametrize("load,args,reader", [
    (loader.get_model, ("기본준비",), torch),
    (camera.load_taegeuk1_resources, (), np),
    (camera.load_stgcn_model, (), torch),
])
def test_concurrent_cold_calls_read_once(monkeypatch, load, args, reader):
    read = Mock(wraps=reader.load)
    monkeypatch.setattr(reader, "load", read)
    start = Barrier(8, timeout=15)

    def first_request():
        start.wait()
        return load(*args)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(first_request) for _ in range(8)]
        results = [future.result(timeout=30) for future in futures]
    assert results[0] is not None
    assert all(item is results[0] for item in results)
    read.assert_called_once()
    assert load.cache_info().currsize == 1
