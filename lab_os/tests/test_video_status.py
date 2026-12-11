"""The video status reports the configured cameras (camera_sources), so the UI
shows only those."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_video


class FakeManager:
    active_statuses = {"cam2": True}


def _client(monkeypatch, registry):
    monkeypatch.setattr(routes_video, "CAMERA_REGISTRY", registry)
    monkeypatch.setattr(routes_video, "get_video_manager", lambda: FakeManager())
    app = FastAPI()
    app.include_router(routes_video.router)
    return TestClient(app)


def test_status_lists_only_the_configured_cameras(monkeypatch):
    body = _client(monkeypatch, {"cam1": 0, "cam2": 1}).get("/api/video/status").json()
    assert body["cameras"] == ["cam1", "cam2"]
    assert body["streams"] == {"cam1": False, "cam2": True}


def test_the_default_config_keeps_six_cameras(monkeypatch):
    registry = {f"cam{i}": i - 1 for i in range(1, 7)}
    body = _client(monkeypatch, registry).get("/api/video/status").json()
    assert body["cameras"] == list(registry)
    assert len(body["streams"]) == 6
