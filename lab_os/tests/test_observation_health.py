import time
from types import SimpleNamespace

from services import observation_service, vlm_service


class FakeVideo:
    def __init__(self, streaming=True, age=0.2):
        self.active_statuses = {"cam2": streaming}
        self.frame_ts = {"cam2": time.time() - age}
        self.frame = object()

    def get_frame_ts(self, cam_id):
        return self.frame_ts.get(cam_id)

    def get_frame(self, cam_id):
        return self.frame


def _patch(monkeypatch, *, video=None, value=60.0, error=None, monitor=None):
    video = video or FakeVideo()
    monkeypatch.setattr(observation_service, "get_video_manager", lambda: video)
    monkeypatch.setattr(observation_service.experiment_service, "get_live_temperatures",
                        lambda: ({"cam2": value} if value is not None else {}))
    monkeypatch.setattr(observation_service.vlm_monitor_service, "get_monitor_status",
                        lambda: monitor or {"running": True, "plan_id": "p1", "batch_id": "b1",
                                            "sample_interval": 10})
    monkeypatch.setattr(observation_service.vlm_service, "get_last_vlm_error", lambda: error)
    monkeypatch.setitem(vlm_service.vlm_node_config, "provider", "1")
    monkeypatch.setitem(vlm_service.vlm_node_config, "model_id", "qwen")
    monkeypatch.setitem(vlm_service.vlm_node_config, "base_url", "http://vlm")


def test_healthy_observation_plane_is_ok(monkeypatch):
    _patch(monkeypatch)
    health = observation_service.get_health("cam2")
    assert health["overall"] == "ok"
    assert health["camera"]["connected"] is True
    assert health["vlm"]["valid"] is True
    assert health["vlm"]["last_read_c"] == 60.0


def test_idle_camera_is_ok_not_degraded(monkeypatch):
    _patch(monkeypatch, video=FakeVideo(streaming=False),
           monitor={"running": False, "plan_id": None, "batch_id": None,
                    "sample_interval": 10})
    health = observation_service.get_health("cam2")
    assert health["overall"] == "ok"
    assert health["state"] == "idle"
    assert health["reasons"] == []
    preflight = observation_service.preflight("cam2")
    assert preflight["overall"] == "ok"
    assert "camera is idle" in preflight["warnings"][0]


def test_stale_streaming_frame_and_missing_provider_block(monkeypatch):
    _patch(monkeypatch, video=FakeVideo(age=30))
    health = observation_service.get_health("cam2")
    assert health["overall"] == "blocked"

    _patch(monkeypatch)
    monkeypatch.setitem(vlm_service.vlm_node_config, "provider", "")
    health = observation_service.get_health("cam2")
    assert health["overall"] == "blocked"
    assert any("not configured" in reason for reason in health["reasons"])


def test_active_run_without_valid_vlm_read_is_degraded(monkeypatch):
    _patch(monkeypatch, value=None)
    health = observation_service.get_health("cam2")
    assert health["overall"] == "degraded"
    assert health["state"] == "running"
    assert any("no valid temperature" in reason for reason in health["reasons"])


def test_chart_gaps_are_degraded(monkeypatch, tmp_path):
    _patch(monkeypatch)
    monkeypatch.setattr(observation_service, "DATA_DIR", str(tmp_path))
    run = tmp_path / "temp_control" / "20260101_010101"
    run.mkdir(parents=True)
    (run / "samples.csv").write_text(
        "elapsed_s,temp_c,power_w,valid_temperature\n"
        "0,25,0,1\n10,30,2,1\n40,40,3,1\n50,45,3,0\n",
        encoding="utf-8",
    )
    health = observation_service.get_health("cam2", run_id="20260101_010101")
    assert health["chart"]["available"] is True
    assert health["chart"]["sample_count"] == 4
    assert health["chart"]["valid_ratio"] == 0.75
    assert health["chart"]["gaps"]
    assert health["overall"] == "degraded"
