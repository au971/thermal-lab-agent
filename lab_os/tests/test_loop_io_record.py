import datetime
import urllib.request

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_vlm
from services import loop_io
from services.loop_io import LabOsLoopIo


def _capture(calls):
    def analyze(video, plan_id, cam_id, batch_id, elapsed, **kwargs):
        calls.append(dict(video=video, plan_id=plan_id, cam_id=cam_id,
                          batch_id=batch_id, elapsed=elapsed, **kwargs))
    return analyze


def _no_network(*_args, **_kwargs):
    raise AssertionError("loop samples must not go over HTTP")


def test_loop_sample_matches_the_record_sample_route(monkeypatch):
    """The in-process call passes exactly what the old HTTP route passed."""
    sample_time = datetime.datetime(2026, 12, 7, 12, 0, 12, 345678)
    via_route, direct = [], []
    monkeypatch.setattr(routes_vlm, "get_video_manager", lambda: "video")
    monkeypatch.setattr(routes_vlm.vlm_service, "analyze_current_frame_temperature",
                        _capture(via_route))
    monkeypatch.setattr(loop_io, "analyze_current_frame_temperature", _capture(direct))
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)

    app = FastAPI()
    app.include_router(routes_vlm.router)
    for plan_id in ("plan_1", None):
        with TestClient(app) as client:
            assert client.post("/api/vlm/record-sample", json={
                "plan_id": plan_id, "cam_id": "cam2", "batch_id": "20261207_120000",
                "elapsed_sec": 12.5, "heat_sec": 60, "cool_sec": 30,
                "current_volt": 5.0, "current_curr": 0.5,
                "sample_time": sample_time.isoformat(),
            }).status_code == 200
        LabOsLoopIo("video").record_sample(
            plan_id, "cam2", "20261207_120000", 12.5, 60, 30, 5.0, 0.5, sample_time)

    assert direct == via_route
    assert [call["plan_id"] for call in direct] == ["plan_1", "20261207_120000"]


def test_loop_sample_without_power_or_time_is_recorded_once(monkeypatch):
    direct, waits = [], []
    monkeypatch.setattr(loop_io, "analyze_current_frame_temperature", _capture(direct))
    monkeypatch.setattr(loop_io, "wait_for_pending_workers", lambda *a, **k: waits.append(1))
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)

    LabOsLoopIo("video").record_sample("plan_1", "cam1", "b1", 3.0, None, None, 0.0, 0.0, None)

    assert len(direct) == 1
    assert direct[0]["sample_time"] is None
    assert direct[0]["heat_sec"] is None and direct[0]["current_volt"] == 0.0
    assert waits == []  # like the route, it does not wait for the OCR/write workers
