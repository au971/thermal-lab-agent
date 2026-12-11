"""The controller calls the Lab OS VLM read and monitor in-process, with the
contract the HTTP routes had: same checks, every failure as LabOsApiError,
same time limits, same state broadcast."""

import threading

import pytest

from automation import lab_os_client as client_mod
from automation.lab_os_client import LabOsApiError, LabOsClient
from services import vlm_monitor_service, vlm_providers, vlm_service


@pytest.fixture
def model_ok(monkeypatch):
    monkeypatch.setattr(vlm_providers, "require_selected_model", lambda config: None)


@pytest.fixture
def broadcasts(monkeypatch):
    sent = []
    import core.events
    monkeypatch.setattr(core.events, "broadcast_event", lambda action, payload: sent.append((action, payload)))
    return sent


def test_read_passes_the_request_through_with_the_route_types(monkeypatch, model_ok):
    seen = {}

    def read(manager, cam_id, width, samples, track_freeze):
        seen.update(cam_id=cam_id, width=width, samples=samples, track_freeze=track_freeze)
        return {"temperature": 41.5}

    monkeypatch.setattr(vlm_service, "read_camera_temperature", read)
    assert LabOsClient().read_vlm("cam2", width=480.0, samples="2", track_freeze=0) == {"temperature": 41.5}
    assert seen == {"cam_id": "cam2", "width": 480, "samples": 2, "track_freeze": False}


def test_every_failure_is_a_lab_os_api_error(monkeypatch, model_ok):
    def bad_input(*args, **kwargs):
        raise ValueError("unknown camera")

    def crash(*args, **kwargs):
        raise OSError("camera gone")

    monkeypatch.setattr(vlm_service, "read_camera_temperature", bad_input)
    with pytest.raises(LabOsApiError, match="400.*unknown camera"):
        LabOsClient().read_vlm("cam9")
    monkeypatch.setattr(vlm_service, "read_camera_temperature", crash)
    with pytest.raises(LabOsApiError, match="camera gone"):
        LabOsClient().read_vlm("cam2")


def test_no_selected_model_fails_before_reading(monkeypatch):
    def no_model(config):
        raise ValueError("no VLM model selected")

    read = []
    monkeypatch.setattr(vlm_providers, "require_selected_model", no_model)
    monkeypatch.setattr(vlm_service, "read_camera_temperature", lambda *a, **k: read.append(1))
    with pytest.raises(LabOsApiError, match="no VLM model selected"):
        LabOsClient().read_vlm("cam2")
    assert read == []


def test_a_read_past_its_limit_fails_like_a_timed_out_request(monkeypatch, model_ok):
    release = threading.Event()
    monkeypatch.setattr(client_mod, "READ_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(vlm_service, "read_camera_temperature", lambda *a, **k: release.wait(2))
    try:
        with pytest.raises(LabOsApiError, match="timed out"):
            LabOsClient().read_vlm("cam2")
    finally:
        release.set()


def test_monitor_start_and_stop_broadcast_and_map_a_busy_monitor(monkeypatch, model_ok, broadcasts):
    started = {}

    def start(**kwargs):
        started.update(kwargs)
        return {"plan_id": "p1", "plan_name": "Agent Control", "batch_id": "b1"}

    monkeypatch.setattr(vlm_monitor_service, "start_monitor", start)
    monkeypatch.setattr(vlm_monitor_service, "stop_monitor", lambda: {"stopped": True})
    result = LabOsClient().start_monitor("cam2", plan_id=None, sample_sec=5, heat_sec=30)
    assert result["plan_name"] == "Agent Control"
    assert started == {"cam_id": "cam2", "plan_id": None, "sample_sec": 5.0, "heat_sec": 30.0,
                       "cool_sec": 0.0, "start_mode": "Agent Control"}
    assert LabOsClient().stop_monitor() == {"stopped": True}
    assert broadcasts == [("state_changed", {"domain": "experiment"})] * 2

    def busy(**kwargs):
        raise RuntimeError("monitor already running")

    monkeypatch.setattr(vlm_monitor_service, "start_monitor", busy)
    with pytest.raises(LabOsApiError, match="409.*already running"):
        LabOsClient().start_monitor("cam2")
