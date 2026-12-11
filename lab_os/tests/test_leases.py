"""Device leases, the envelope, the thermal guard and the external watchdog."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services import hardware_ownership, leases, thermal_guard


def test_acquire_is_exclusive_and_all_or_nothing():
    leases.acquire(["dc:mp711057:CH1", "camera:cam2"], "run:a", "temperature")
    with pytest.raises(leases.HardwareBusyError, match="run:a"):
        leases.acquire(["camera:cam3", "camera:cam2"], "run:b", "protocol")
    # Nothing of the failed request was taken.
    assert {item["resource"] for item in leases.list_leases()} == {"dc:mp711057:CH1", "camera:cam2"}
    leases.acquire(["camera:cam3"], "run:b", "protocol")


def test_whole_supply_conflicts_with_its_channels_only():
    leases.acquire(["dc:spd3303c:*"], "run:a", "autonomous_loop")
    with pytest.raises(leases.HardwareBusyError):
        leases.acquire(["dc:spd3303c:CH2"], "run:b", "manual")
    leases.acquire(["dc:mp711057:CH1"], "run:b", "manual")
    leases.release("run:a")
    leases.acquire(["dc:spd3303c:CH2"], "run:b", "manual")
    with pytest.raises(leases.HardwareBusyError):
        leases.acquire(["dc:spd3303c:*"], "run:c", "manual")


def test_same_owner_nests_and_releases_only_what_it_added():
    parent = leases.acquire(["dc:mp711057:CH1", "laser:808"], "run:p", "protocol")
    child = leases.acquire(["dc:mp711057:CH1", "camera:cam2"], "run:p", "temperature")
    assert parent == ["dc:mp711057:CH1", "laser:808"]
    assert child == ["camera:cam2"]
    leases.release("run:p", child)
    assert {item["resource"] for item in leases.list_leases()} == {"dc:mp711057:CH1", "laser:808"}


def test_invalid_resource_is_refused():
    with pytest.raises(ValueError):
        leases.acquire(["toaster"], "x", "manual")


def test_expired_lease_runs_safe_action_and_frees_device(safe_actions):
    leases.acquire(["dc:mp711057:CH1"], "run:dead", "temperature", ttl=0.01)
    time.sleep(0.03)
    expired = leases.expire_overdue()
    assert [item["resource"] for item in expired] == ["dc:mp711057:CH1"]
    assert safe_actions == ["dc:mp711057:CH1"]
    assert leases.list_leases() == []
    leases.acquire(["dc:mp711057:CH1"], "run:new", "manual")


def test_acquire_over_an_expired_lease_cuts_it_first(safe_actions):
    leases.acquire(["laser:808"], "run:dead", "protocol", ttl=0.01)
    time.sleep(0.03)
    leases.acquire(["laser:808"], "run:new", "manual")
    assert safe_actions == ["laser:808"]
    assert leases.holder("laser:808")["owner"] == "run:new"


def test_heartbeat_keeps_a_live_owner_and_stops_for_a_dead_one(safe_actions):
    alive = threading.Event()
    alive.set()
    lease = leases.Lease(["camera:cam1"], "run:hb", "protocol", ttl=0.3, heartbeat_sec=0.05)
    lease.watch(alive.is_set)
    time.sleep(0.5)
    assert leases.expire_overdue() == []          # renewed past its 0.3 s TTL
    alive.clear()                                 # owner crashed: no more renewals
    time.sleep(0.5)
    assert [item["resource"] for item in leases.expire_overdue()] == ["camera:cam1"]
    lease.release()


def test_lease_watching_a_thread_stops_when_the_thread_dies(safe_actions):
    done = threading.Event()
    worker = threading.Thread(target=done.wait)
    worker.start()
    lease = leases.Lease(["dc:mp711057:CH1"], "run:t", "autonomous_loop", ttl=0.3,
                         heartbeat_sec=0.05).watch(worker)
    time.sleep(0.4)
    assert leases.expire_overdue() == []
    done.set()
    worker.join()
    time.sleep(0.5)
    assert [item["owner"] for item in leases.expire_overdue()] == ["run:t"]
    assert safe_actions == ["dc:mp711057:CH1"]
    lease.release()


def test_restart_recovery_ends_every_left_over_lease(safe_actions):
    leases.acquire(["dc:mp711057:*", "laser:jasper"], "run:old", "protocol")
    records = leases.recover_after_restart()
    assert {item["resource"] for item in records} == {"dc:mp711057:*", "laser:jasper"}
    assert set(safe_actions) == {"dc:mp711057:*", "laser:jasper"}
    assert leases.list_leases() == []


def test_lease_end_notifies_ui_and_agent():
    import database
    from core import events
    from models import AgentEventDB

    seen = []
    token = events.subscribe(events.UI_TOPIC, lambda _t, payload: seen.append(payload["action"]))
    try:
        leases.acquire(["laser:808"], "run:x", "protocol")
        leases.force_release("laser:808", actor="tester")
    finally:
        events.unsubscribe(token)
    assert "show_system_toast" in seen
    with database.SessionLocal() as db:
        kinds = [row.kind for row in db.query(AgentEventDB).all()]
    assert "lease_expired" in kinds


def test_resources_from_declared(monkeypatch):
    from core import power_supply

    monkeypatch.setattr(power_supply.power_ctrl, "_active", "mp711057")
    assert leases.resources_from_declared(
        ["dc", "dc:CH2", "cam2", "camera:cam3", "laser", "jasper", "thermocouple", "cam2"]
    ) == ["dc:mp711057:*", "dc:mp711057:CH2", "camera:cam2", "camera:cam3", "laser:808", "laser:jasper"]


def test_lease_api_lists_and_force_releases(safe_actions):
    from api import routes_leases

    app = FastAPI()
    app.include_router(routes_leases.router)
    client = TestClient(app)
    leases.acquire(["dc:mp711057:*"], "run:a", "protocol")
    body = client.get("/api/leases").json()
    assert body["leases"][0]["owner"] == "run:a"
    released = client.post("/api/leases/dc%3Amp711057%3A%2A/release", headers={"X-Lab-Actor": "alice"})
    assert released.status_code == 200
    assert released.json()["reason"] == "released by alice"
    assert safe_actions == ["dc:mp711057:*"]
    assert client.post("/api/leases/camera:cam1/release").status_code == 404
    assert client.post("/api/leases/nonsense/release").status_code == 422


# ---- manual changes and global settings ------------------------------------------

def test_manual_change_holds_a_transient_lease_and_releases_it():
    with hardware_ownership.hardware_change(["laser:808"]) as lease:
        assert leases.holder("laser:808")["kind"] == "manual"
        with pytest.raises(leases.HardwareBusyError):
            leases.acquire(["laser:808"], "run:b", "protocol")
    assert leases.list_leases() == []
    assert lease.owner.startswith("manual:")


def test_global_change_refused_while_a_run_holds_any_lease():
    leases.acquire(["camera:cam4"], "run:a", "protocol")
    with pytest.raises(leases.HardwareBusyError):
        with hardware_ownership.hardware_change():
            pass
    leases.release("run:a")
    with hardware_ownership.hardware_change():
        pass


def test_laser_toggle_is_refused_while_a_run_owns_the_laser(monkeypatch):
    from api import routes_laser

    laser = Mock(is_on=False)
    laser.turn_on.return_value = True
    monkeypatch.setattr(routes_laser, "laser_ctrl", laser)
    app = FastAPI()
    app.include_router(routes_laser.router)
    client = TestClient(app)
    leases.acquire(["laser:808"], "run:loop", "autonomous_loop")
    assert client.post("/api/laser/toggle?state=true").status_code == 409
    laser.turn_on.assert_not_called()
    leases.release("run:loop")
    assert client.post("/api/laser/toggle?state=true").status_code == 200


# ---- protocol and script holders ----------------------------------------------------

def test_protocol_holds_declared_devices_for_its_run(monkeypatch):
    from automation import protocol_runs

    from core import power_supply

    monkeypatch.setattr(power_supply.power_ctrl, "_active", "mp711057")
    lease = protocol_runs._hold_declared_devices("p1", {"devices": ["dc:CH1", "laser", "pt100"]})
    try:
        assert {item["resource"] for item in leases.list_leases()} == {"dc:mp711057:CH1", "laser:808"}
        assert all(item["owner"] == "run:p1" for item in leases.list_leases())
        # A child temperature run of the same protocol shares the channel.
        child = leases.acquire(["dc:mp711057:CH1", "camera:cam2"], "run:p1", "temperature")
        assert child == ["camera:cam2"]
        with pytest.raises(leases.HardwareBusyError):
            leases.acquire(["dc:mp711057:CH1"], "run:other", "temperature")
    finally:
        lease.release()
    bare = protocol_runs._hold_declared_devices("p2", {"devices": ["pt100"]})
    assert bare.resources == []          # nothing declared, but the heartbeat runs
    bare.release()


def test_script_devices_are_leased_while_the_script_runs(monkeypatch, tmp_path):
    from services import script_runner

    seen = {}

    def fake_run(*_args, **_kwargs):
        seen["leases"] = leases.list_leases()
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    script = tmp_path / "scripts" / "probe.py"
    script.parent.mkdir()
    script.write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setattr(script_runner, "SCRIPT_ROOT", script.parent)
    monkeypatch.setattr(script_runner, "WORKSPACE", tmp_path)
    monkeypatch.setattr(script_runner, "RESULT_ROOT", tmp_path / "results")
    monkeypatch.setattr(script_runner, "LOG_PATH", tmp_path / "logs" / "scripts.jsonl")
    monkeypatch.setattr(script_runner.subprocess, "run", fake_run)
    result = script_runner.run_script("probe.py", confirmed=True, devices=["laser:808", "cam3"])
    assert result["ok"] and result["devices"] == ["laser:808", "camera:cam3"]
    assert {item["resource"] for item in seen["leases"]} == {"laser:808", "camera:cam3"}
    assert all(item["owner"].startswith("script:") for item in seen["leases"])
    assert leases.list_leases() == []

    leases.acquire(["laser:808"], "run:busy", "protocol")
    with pytest.raises(leases.HardwareBusyError):
        script_runner.run_script("probe.py", confirmed=True, devices=["laser:808"])
    with pytest.raises(script_runner.ScriptError):
        script_runner.run_script("probe.py", confirmed=True, devices=["toaster"])


# ---- electrical envelope --------------------------------------------------------------

def test_envelope_applies_to_every_dc_write_through_the_proxy(monkeypatch):
    from core.power_supply import PowerProxy
    from devices.envelope import SafetyEnvelopeError

    runtime = Mock()
    runtime.target_channel.side_effect = lambda channel: channel
    runtime.channel_states = {}
    proxy = PowerProxy.__new__(PowerProxy)
    proxy._active = "spd3303c"
    monkeypatch.setattr(PowerProxy, "_runtime", lambda self: runtime)
    with pytest.raises(SafetyEnvelopeError, match="3.2 A"):
        proxy.write_channel_params("CH1", 5, 3.5, True)
    with pytest.raises(SafetyEnvelopeError, match="30 V"):  # global envelope is stricter than the SPD
        proxy.write_channel_params("CH1", 33, 0.1, True)
    with pytest.raises(SafetyEnvelopeError, match="OVP"):
        proxy.set_protection(ovp=40)
    runtime.write_channel_params.assert_not_called()
    runtime.set_protection.assert_not_called()
    # Switching off is never refused, whatever the numbers say.
    proxy.write_channel_params("CH1", 99, 99, False)
    runtime.write_channel_params.assert_called_once()


def test_envelope_power_limit_and_bound_driver_limits(monkeypatch):
    from devices import envelope

    monkeypatch.setattr(envelope, "get_config", lambda key, default=None:
                        {"safety_max_power_w": 50.0}.get(key, default))
    envelope.check_dc_write("mp711057", "CH1", 10, 5, True)
    with pytest.raises(envelope.SafetyEnvelopeError, match="W"):
        envelope.check_dc_write("mp711057", "CH1", 20, 5, True)
    with pytest.raises(envelope.SafetyEnvelopeError):
        envelope.check_dc_write("mp711057", "CH1", float("nan"), 1, True)
    monkeypatch.setattr(envelope, "_binding_limits",
                        lambda device_id, channel: {"max_voltage_v": 12.0, "max_current_a": 2.0})
    with pytest.raises(envelope.SafetyEnvelopeError, match="12 V"):
        envelope.check_dc_write("driver:custom", "MAIN", 13, 1, True)
    with pytest.raises(envelope.SafetyEnvelopeError):
        envelope.check_setpoint("driver:custom", "MAIN", "set_current", 2.5)
    envelope.check_setpoint("driver:custom", "MAIN", "set_voltage", 11)


def test_power_route_maps_envelope_violation_to_422(monkeypatch):
    from api import routes_power
    from devices.envelope import SafetyEnvelopeError

    power = Mock(active="mp711057")
    power.write_channel_params.side_effect = SafetyEnvelopeError("31 V exceeds the 30 V limit")
    monkeypatch.setattr(routes_power, "power_ctrl", power)
    app = FastAPI()
    app.include_router(routes_power.router)
    response = TestClient(app).post("/api/power/write",
                                    json={"channel": "CH1", "voltage": 31, "current": 1, "is_on": True})
    assert response.status_code == 422
    assert leases.list_leases() == []


def test_controller_limits_match_the_device_envelope(monkeypatch):
    from automation.control import runtime as rt

    monkeypatch.setattr(rt.power_ctrl, "_active", "spd3303c")
    limits = rt.device_safety_limits()
    assert limits["max_voltage_v"] == 30.0 and limits["max_current_a"] == 3.2


# ---- thermal guard ---------------------------------------------------------------------

def _wait_for(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_thermal_guard_trips_on_two_consecutive_readings(safe_actions, monkeypatch):
    monkeypatch.setattr(thermal_guard, "_last_trip", None)
    thermal_guard.start()
    leases.acquire(["dc:mp711057:CH1", "camera:cam2"], "run:hot", "temperature")
    thermal_guard.publish_reading("cam2", 101.0)
    thermal_guard.publish_reading("cam3", 105.0)    # another camera: its own streak
    thermal_guard.publish_reading("cam2", 99.0)     # resets cam2
    thermal_guard.publish_reading("cam2", 100.0)
    thermal_guard.publish_reading("cam2", None)     # an invalid reading neither trips nor resets
    time.sleep(0.1)
    assert "all" not in safe_actions
    thermal_guard.publish_reading("cam2", 100.5)
    assert _wait_for(lambda: thermal_guard.last_trip() is not None, timeout=5)
    assert leases.list_leases() == []
    trip = thermal_guard.last_trip()
    assert trip["cam_id"] == "cam2" and trip["temp_c"] == 100.5
    assert set(trip["revoked"]) == {"dc:mp711057:CH1", "camera:cam2"}
    assert safe_actions[0] == "all"


def test_vlm_read_publishes_the_reading(monkeypatch):
    import numpy as np
    from services import vlm_service

    seen = []
    monkeypatch.setattr(vlm_service, "publish_reading",
                        lambda cam, temp, source="": seen.append((cam, temp, source)))
    monkeypatch.setattr(vlm_service, "_do_vlm_request", lambda *a, **k: 42.0)
    frame = np.full((480, 640, 3), 128, dtype=np.uint8)
    manager = Mock()
    manager.get_all_current_frames.return_value = {"cam1": frame}
    manager.get_frame_ts.return_value = time.time()
    result = vlm_service.read_camera_temperature(manager, "cam1", samples=1, track_freeze=False)
    assert result["valid"] and result["temp_c"] == 42.0
    assert seen == [("cam1", 42.0, "vlm_read")]


# ---- external watchdog -----------------------------------------------------------------

def test_external_watchdog_releases_overdue_leases_only(monkeypatch):
    import power_watchdog

    now = time.time()
    listing = {"leases": [
        {"resource": "dc:mp711057:CH1", "owner": "run:a",
         "expires_at": leases._iso(now - 30)},
        {"resource": "camera:cam2", "owner": "run:b", "expires_at": leases._iso(now - 2)},
    ]}
    posted = []
    monkeypatch.setattr(power_watchdog.requests, "get",
                        lambda url, **kw: SimpleNamespace(json=lambda: listing))
    monkeypatch.setattr(power_watchdog.requests, "post",
                        lambda url, **kw: posted.append((url, kw["headers"])) or SimpleNamespace(status_code=200))
    released = power_watchdog.release_overdue_leases("tok", now=now)
    assert released == ["dc:mp711057:CH1"]
    url, headers = posted[0]
    assert url.endswith("/api/leases/dc%3Amp711057%3ACH1/release")
    assert headers["X-Auth-Token"] == "tok"


def test_external_watchdog_forces_spd_off_over_visa(monkeypatch):
    import sys
    import power_watchdog

    inst = Mock()
    rm = Mock()
    rm.list_resources.return_value = ("ASRL3::INSTR", "USB0::0xF4EC::0x1430::SPD3X::INSTR")
    rm.open_resource.return_value = inst
    monkeypatch.setitem(sys.modules, "pyvisa", SimpleNamespace(ResourceManager=lambda: rm))
    monkeypatch.setattr(power_watchdog.time, "sleep", lambda _s: None)
    assert power_watchdog.force_off_spd() is True
    rm.open_resource.assert_called_once_with("USB0::0xF4EC::0x1430::SPD3X::INSTR")
    assert [c.args[0] for c in inst.write.call_args_list] == ["OUTP CH1,OFF", "OUTP CH2,OFF"]
    inst.close.assert_called_once()
    rm.list_resources.return_value = ()
    assert power_watchdog.force_off_spd() is False


def test_external_watchdog_backend_token_distinguishes_down(monkeypatch):
    import power_watchdog

    def down(*_a, **_k):
        raise ConnectionError("refused")

    monkeypatch.setattr(power_watchdog.requests, "get", down)
    assert power_watchdog.backend_token() is None
    assert power_watchdog.backend_alive() is False
    monkeypatch.setattr(power_watchdog.requests, "get",
                        lambda *a, **k: SimpleNamespace(json=lambda: {"token": "t"}))
    assert power_watchdog.backend_token() == "t"
