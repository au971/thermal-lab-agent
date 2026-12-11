import time

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_vlm
from services import vlm_service


class FakeVideo:
    def __init__(self, frame, ts=None):
        self.frame = frame
        self.ts = time.time() if ts is None else ts

    def get_all_current_frames(self):
        if self.frame is None:
            return {}
        return {"cam2": self.frame}

    def get_frame_ts(self, cam_id):
        return self.ts


@pytest.fixture(autouse=True)
def reset_freeze(monkeypatch):
    monkeypatch.setattr(vlm_service, "_frame_signatures", {})
    monkeypatch.setitem(vlm_service._last_error, "message", None)


def test_loop_record_sample_endpoint_does_not_use_the_monitor(monkeypatch):
    calls = {}
    monkeypatch.setattr(routes_vlm, "get_video_manager", lambda: "video")
    monkeypatch.setattr(
        routes_vlm.vlm_service, "analyze_current_frame_temperature",
        lambda video, plan_id, cam_id, batch_id, elapsed, **kwargs: calls.update(
            video=video, plan_id=plan_id, cam_id=cam_id, batch_id=batch_id,
            elapsed=elapsed, **kwargs),
    )
    app = FastAPI()
    app.include_router(routes_vlm.router)
    with TestClient(app) as client:
        response = client.post("/api/vlm/record-sample", json={
            "plan_id": "free-form-plan", "cam_id": "cam2", "batch_id": "20261207_120000",
            "elapsed_sec": 12.5, "heat_sec": 60, "cool_sec": 30,
            "current_volt": 5.0, "current_curr": 0.5,
            "sample_time": "2026-12-07T12:00:12",
        })
    assert response.status_code == 200
    assert calls["video"] == "video"
    assert calls["plan_id"] == "free-form-plan"
    assert calls["elapsed"] == 12.5
    assert calls["heat_sec"] == 60


def test_read_returns_a_fresh_ocr_value(monkeypatch):
    frame = np.full((120, 160, 3), 50, dtype=np.uint8)
    monkeypatch.setattr(vlm_service, "_do_vlm_request", lambda *args: 42.5)

    result = vlm_service.read_camera_temperature(FakeVideo(frame), "cam2", samples=1)

    assert result["valid"] is True
    assert result["temp_c"] == pytest.approx(42.5)
    assert result["frames_ok"] == 1


def test_read_rejects_a_frozen_frame(monkeypatch):
    frame = np.full((120, 160, 3), 50, dtype=np.uint8)
    calls = {"n": 0}

    def ocr(*args):
        calls["n"] += 1
        return 40.0

    monkeypatch.setattr(vlm_service, "_do_vlm_request", ocr)
    manager = FakeVideo(frame)

    assert vlm_service.read_camera_temperature(manager, "cam2", samples=1)["valid"] is True
    assert vlm_service.read_camera_temperature(manager, "cam2", samples=1)["valid"] is True
    frozen = vlm_service.read_camera_temperature(manager, "cam2", samples=1)

    assert frozen["valid"] is False
    assert calls["n"] == 2


def test_read_rejects_a_black_frame(monkeypatch):
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    monkeypatch.setattr(vlm_service, "_do_vlm_request", lambda *args: 40.0)

    result = vlm_service.read_camera_temperature(FakeVideo(frame), "cam2", samples=1)

    assert result["valid"] is False
    assert result["error"]


def test_read_reports_a_missing_frame():
    result = vlm_service.read_camera_temperature(FakeVideo(None), "cam2", samples=1)

    assert result["valid"] is False
    assert "unavailable" in result["error"]


def test_vlm_read_route(monkeypatch):
    monkeypatch.setattr(
        routes_vlm,
        "read_camera_temperature",
        lambda *args, **kwargs: {"valid": True, "temp_c": 36.5, "error": None},
    )
    monkeypatch.setattr(routes_vlm, "get_video_manager", lambda: FakeVideo(None))
    app = FastAPI()
    app.include_router(routes_vlm.router)

    with TestClient(app) as client:
        response = client.post("/api/vlm/read", json={"cam_id": "cam2", "width": 960})

    assert response.status_code == 200
    assert response.json()["temp_c"] == 36.5


def test_vlm_read_route_rejects_an_unknown_camera(monkeypatch):
    app = FastAPI()
    app.include_router(routes_vlm.router)

    with TestClient(app) as client:
        response = client.post("/api/vlm/read", json={"cam_id": "cam9"})

    assert response.status_code == 400


def test_monitor_stop_route_forwards(monkeypatch):
    calls = {}

    def stop():
        calls["stop"] = True
        return {"status": "success", "was_running": True}

    monkeypatch.setattr(routes_vlm.monitors, "stop_monitor", stop)
    app = FastAPI()
    app.include_router(routes_vlm.router)

    with TestClient(app) as client:
        stopped = client.post("/api/vlm/monitor/stop", json={})

    assert calls["stop"] is True
    assert stopped.json()["was_running"] is True
