from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_experiment, routes_power, routes_temp_control, routes_video
from core import power_supply
from services import experiment_service, hardware_ownership
from automation import controller as temperature
from automation.control import preflight as control_preflight
from automation.control import runtime as control_runtime


SPEC = {"cam_id": "cam2", "steps": [{"type": "wait"}], "sample_sec": 10,
        "profile_name": "plate_r27"}
POWER_ON = {"channel": "CH1", "voltage": 4, "current": 0.2, "is_on": True}
POWER_OFF = {**POWER_ON, "is_on": False}


def _start_directly(spec=SPEC):
    """Call the spec executor in-process.

    Multi-step specs no longer have a public HTTP start route: they are
    proposed and approved through /api/experiment-runs/*. These tests exercise
    the executor's ownership semantics directly.
    """
    try:
        temperature.start_spec(dict(spec))
        return 200, None
    except hardware_ownership.HardwareBusyError as exc:
        return 409, str(exc)
    except Exception as exc:  # ValueError / RuntimeError (cancelled, invalid)
        return 400, str(exc)


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setattr(control_runtime, "_state", {**temperature.get_status(), "running": False})
    monkeypatch.setattr(control_runtime, "_stop_event", Event())
    monkeypatch.setattr(control_runtime, "_thread", None)
    monkeypatch.setattr(experiment_service, "_run_state", experiment_service.ExperimentRunState())

    power = Mock(active="mp711057")
    power.is_connected.return_value = True
    power.read_hardware_params.return_value = ("0.000", "0.000", False)
    power.get_devices.return_value = []
    power.get_status.return_value = {"is_connected": True, "is_on": False}
    power.write_channel_params.return_value = {"status": "success"}
    monkeypatch.setattr(routes_power, "power_ctrl", power)
    monkeypatch.setattr(control_runtime, "power_ctrl", power)
    # leases.dc() without a device_id reads core.power_supply.power_ctrl.active,
    # which otherwise comes from the machine's config.local.json.
    monkeypatch.setattr(power_supply, "power_ctrl", power)

    camera = Mock(active_statuses={"cam2": True})
    camera.toggle_stream.return_value = True
    monkeypatch.setattr(routes_video, "get_video_manager", lambda: camera)
    probe = Mock(return_value={"cam2": True})
    monkeypatch.setattr(routes_video, "probe_cameras", probe)

    app = FastAPI()
    for routes in (routes_power, routes_video, routes_experiment, routes_temp_control):
        app.include_router(routes.router)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, power=power, camera=camera, probe=probe)


def test_preflight_reserves_devices_and_can_be_cancelled(lab, monkeypatch):
    entered = Event()
    proceed = Event()

    def preflight(_config):
        entered.set()
        assert proceed.wait(5)
        return 27.0

    monkeypatch.setattr(control_preflight, "_preflight", preflight)
    with ThreadPoolExecutor(max_workers=1) as executor:
        start = executor.submit(_start_directly)
        try:
            assert entered.wait(5)
            assert lab.client.get("/api/temp-control/status").json()["phase"] == "preflight"
            assert lab.client.get("/api/power/status/CH1").json()["is_connected"]
            assert lab.client.get("/api/video/status").json()["streams"]["cam2"]

            with pytest.raises(hardware_ownership.HardwareBusyError):
                temperature.start_control({"cam_id": "cam3", "target_c": 40})
            assert lab.client.post("/api/power/device", json={"device_id": "spd3303c"}).status_code == 409
            assert lab.client.post("/api/power/write", json=POWER_OFF).status_code == 409
            assert lab.client.get("/api/video/toggle?cam_id=cam2&run=false").status_code == 409
            assert lab.client.get("/api/video/toggle?cam_id=cam3&run=false").status_code == 200
            assert lab.client.get("/api/video/probe").status_code == 409
            assert lab.client.post("/api/experiment/toggle?run=false").status_code == 409
            assert lab.client.post("/api/experiment/toggle?run=true").status_code == 409
            assert lab.client.post("/api/experiment/settings/vlm", json={"sample_interval": 5}).status_code == 409
            lab.power.set_active.assert_not_called()
            lab.power.write_channel_params.assert_not_called()
            lab.camera.toggle_stream.assert_called_once_with("cam3", False)
            lab.probe.assert_not_called()

            stop = lab.client.post("/api/temp-control/stop")
            assert stop.json()["status"] == "stopping"
        finally:
            proceed.set()
        response_status, response_detail = start.result(timeout=5)

    assert response_status == 400
    assert "cancelled" in response_detail
    assert not any(call.args[-1] for call in lab.power.write_channel_params.call_args_list)
    assert not lab.client.get("/api/temp-control/status").json()["running"]
    assert lab.client.post("/api/power/write", json=POWER_ON).status_code == 200


def test_stop_prevents_a_later_on_command_and_releases_device(lab, monkeypatch, thermal_profile):
    thermal_profile("plate_r27")
    entered = Event()
    proceed = Event()

    def run(config):
        entered.set()
        assert proceed.wait(5)
        control_runtime._energize(config["channel"], 4, 0.2)
        lab.power.write_channel_params(config["channel"], 0, 0, False)
        with control_runtime._lock:
            control_runtime._state.update(running=False, phase="stopped")

    monkeypatch.setattr(control_preflight, "_preflight", lambda _config: 27.0)
    monkeypatch.setattr(control_runtime, "_probe_resistance", lambda *_args: 27.0)
    from automation.control import spec as spec_control
    monkeypatch.setattr(spec_control, "_run_spec", run)

    assert _start_directly()[0] == 200
    try:
        assert entered.wait(5)
        assert lab.client.post("/api/temp-control/stop").json()["status"] == "stopping"
        assert lab.client.post("/api/power/write", json=POWER_ON).status_code == 409
    finally:
        proceed.set()
        control_runtime._thread.join(5)

    assert not control_runtime._thread.is_alive()
    lab.power.write_channel_params.assert_called_once_with("CH1", 0, 0, False)
    assert lab.client.post("/api/power/write", json=POWER_ON).status_code == 200


def test_existing_output_is_preserved_when_temperature_start_is_rejected(lab):
    lab.power.read_hardware_params.return_value = ("4.000", "0.200", True)
    status, detail = _start_directly()
    assert status == 409
    assert "output is already on" in detail
    lab.power.write_channel_params.assert_not_called()
    assert lab.client.post("/api/power/write", json=POWER_OFF).status_code == 200


def test_autonomous_loop_owns_devices_until_it_releases(lab):
    from services.loop_io import LabOsLoopIo

    plan = {"cam_id": "cam2", "rounds": [{"cam": "cam2"}]}
    lease = LabOsLoopIo(Mock()).claim_devices(plan, "loop_1")
    worker = Mock()
    worker.is_alive.return_value = True
    lease.watch(worker)
    try:
        assert _start_directly()[0] == 409
        assert lab.client.post("/api/power/write", json=POWER_ON).status_code == 409
        assert lab.client.get("/api/video/toggle?cam_id=cam2&run=false").status_code == 409
    finally:
        lease.release()
    assert lab.client.post("/api/power/write", json=POWER_ON).status_code == 200
