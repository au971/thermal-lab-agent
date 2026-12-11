from types import SimpleNamespace

import pytest

from automation.protocol_capabilities import ProtocolCapabilityProvider
from lab_sdk.errors import ProtocolError


def test_ensure_accepts_a_boolean_predicate_or_a_named_condition():
    provider = ProtocolCapabilityProvider(run_id="p")
    assert provider.ensure(True)["checked"] is True
    with pytest.raises(ProtocolError, match="cam2 readout invalid"):
        provider.ensure(False, reason="cam2 readout invalid")
    with pytest.raises(ProtocolError, match="Unknown safety condition"):
        provider.ensure("nonsense")


def test_run_loop_starts_and_waits_for_a_silent_child(monkeypatch):
    started = {}
    from automation import loop as loop_engine
    from automation.runs import service as runs
    import core.video
    import services.loop_io

    monkeypatch.setattr(loop_engine, "start", lambda io, plan, campaign_id=None: (
        started.update(plan=plan) or SimpleNamespace(run_id="loop_child")))
    monkeypatch.setattr(services.loop_io, "LabOsLoopIo", lambda video: object())
    monkeypatch.setattr(core.video, "get_video_manager", lambda: None)
    monkeypatch.setattr(runs, "get_run", lambda run_id: {
        "run_id": run_id, "status": "succeeded", "outcome": {"rounds_done": 1},
    })

    provider = ProtocolCapabilityProvider(run_id="protocol_parent")
    result = provider.run_loop(
        rounds=[{"cam": "cam2", "heat_sec": 1, "cool_sec": 1}],
        hardware="dc", plan_id="plan_1",
    )
    assert result["status"] == "succeeded"
    assert started["plan"]["agent_silent"] is True
    assert started["plan"]["parent_run_id"] == "protocol_parent"


def test_run_spec_and_steady_state_use_the_parent_as_the_only_pending_parent(monkeypatch):
    from automation.runs import service as runs

    calls = []
    monkeypatch.setattr(runs, "propose_spec", lambda cfg, ignore_run_id=None: (
        calls.append(("spec", cfg, ignore_run_id)) or
        {"run_id": "spec_child", "status": "awaiting_approval"}))
    monkeypatch.setattr(runs, "approve", lambda run_id: {
        "run_id": run_id, "status": "queued",
    })
    monkeypatch.setattr(runs, "propose_steady_state", lambda *args, **kwargs: (
        calls.append(("steady", args, kwargs)) or
        {"run_id": "steady_child", "status": "awaiting_approval"}))
    monkeypatch.setattr(runs, "get_run", lambda run_id: {
        "run_id": run_id, "status": "succeeded", "outcome": {"met": True},
    })
    monkeypatch.setattr(runs, "cancel", lambda run_id: {"status": "cancelled"})

    provider = ProtocolCapabilityProvider(run_id="protocol_parent")
    provider.run_spec(
        steps=[{"type": "wait", "until": {"max_sec": 1}}],
        safety={"max_power_w": 6},
        cam_id="cam2", plan_id="plan_1",
    )
    provider.run_steady_state(cam_id="cam2")

    assert calls[0][0] == "spec"
    assert calls[0][2] == "protocol_parent"
    assert calls[0][1]["agent_silent"] is True
    assert calls[1][0] == "steady"
    assert calls[1][2]["ignore_run_id"] == "protocol_parent"


def test_each_child_measurement_gets_a_unique_request_id(monkeypatch):
    from automation.runs import service as runs

    requests = []
    counter = {"n": 0}

    def fake_propose_spec(cfg, ignore_run_id=None):
        requests.append(cfg["request_id"])
        counter["n"] += 1
        return {"run_id": f"spec_{counter['n']}", "status": "awaiting_approval"}

    monkeypatch.setattr(runs, "propose_spec", fake_propose_spec)
    monkeypatch.setattr(runs, "approve",
                        lambda run_id: {"run_id": run_id, "status": "succeeded"})
    monkeypatch.setattr(runs, "get_run",
                        lambda run_id: {"run_id": run_id, "status": "succeeded"})

    provider = ProtocolCapabilityProvider(run_id="protocol_parent")
    steps = [{"type": "wait", "until": {"max_sec": 1}}]
    provider.run_spec(steps=steps, safety={"max_power_w": 6}, cam_id="cam2",
                      plan_id="plan_1")
    provider.run_spec(steps=steps, safety={"max_power_w": 6}, cam_id="cam2",
                      plan_id="plan_1")

    assert requests == ["protocol:protocol_parent:spec:1",
                        "protocol:protocol_parent:spec:2"]


# ---- open-loop DC and lasers --------------------------------------------------

@pytest.fixture
def hw(monkeypatch):
    """Mocked supply, 808 module and Jasper; leases go to the test database."""
    from unittest.mock import Mock
    from core import jasper_controller, laser_controller, power_supply

    power = Mock(active="mp711057")
    power.read_hardware_params.return_value = ("5.000", "0.500", True)
    laser = Mock(is_on=False, ser=Mock(is_open=True))
    laser.turn_on.side_effect = lambda: setattr(laser, "is_on", True) or True
    laser.turn_off.side_effect = lambda: setattr(laser, "is_on", False) or True
    jasper = Mock()
    jasper.get_status.return_value = {"shutter": "CLOSED"}
    jasper.set_shutter.side_effect = lambda opening, confirm=False: {"shutter": "OPEN" if opening else "CLOSED"}
    jasper.set_power.side_effect = lambda w: {"power_setpoint_w": w}
    monkeypatch.setattr(power_supply, "power_ctrl", power)
    monkeypatch.setattr(laser_controller, "laser_ctrl", laser)
    monkeypatch.setattr(jasper_controller, "jasper_ctrl", jasper)
    return SimpleNamespace(power=power, laser=laser, jasper=jasper)


def test_set_output_leases_the_channel_and_writes_through_the_proxy(hw, safe_actions):
    from services import leases

    provider = ProtocolCapabilityProvider(run_id="p1")
    result = provider.set_output("CH1", 5, 0.5, on=True)
    hw.power.write_channel_params.assert_called_once_with("CH1", 5.0, 0.5, True)
    assert result["voltage_v"] == 5.0 and result["is_on"] is True
    assert leases.holder("dc:mp711057:CH1")["owner"] == "run:p1"
    assert provider.energized == ["dc:mp711057:CH1"]
    # Ending the protocol switches off what it switched on.
    assert provider.safe_end() == {"dc:mp711057:CH1": True}
    assert safe_actions == ["dc:mp711057:CH1"]


def test_set_output_refuses_a_channel_another_run_holds(hw):
    from services import leases

    leases.acquire(["dc:mp711057:CH1"], "run:other", "temperature")
    with pytest.raises(ProtocolError, match="run:other"):
        ProtocolCapabilityProvider(run_id="p1").set_output("CH1", 5, 0.5)
    hw.power.write_channel_params.assert_not_called()


def test_set_output_reports_an_envelope_violation_as_a_protocol_error(hw):
    from devices.envelope import SafetyEnvelopeError

    hw.power.write_channel_params.side_effect = SafetyEnvelopeError("31 V exceeds the 30 V limit")
    with pytest.raises(ProtocolError, match="30 V limit"):
        ProtocolCapabilityProvider(run_id="p1").set_output("CH1", 31, 1)


def test_all_off_skips_devices_another_run_holds(hw, safe_actions):
    from services import leases

    leases.acquire(["laser:808"], "run:other", "autonomous_loop")
    result = ProtocolCapabilityProvider(run_id="p1").all_off()
    assert result["laser:808"].startswith("skipped")
    assert set(safe_actions) == {"dc:mp711057:CH1", "dc:mp711057:CH2", "laser:jasper"}


def test_808_laser_on_off_and_ensure(hw):
    provider = ProtocolCapabilityProvider(run_id="p1")
    assert provider.laser(True)["is_on"] is True
    with pytest.raises(ProtocolError, match="808 nm laser is on"):
        provider.ensure("laser_off")
    assert provider.laser(False)["is_on"] is False
    assert provider.ensure("laser_off")["checked"] is True


def test_jasper_exposure_is_real_and_always_ends_with_the_shutter_closed(hw, monkeypatch):
    provider = ProtocolCapabilityProvider(run_id="p1")
    monkeypatch.setattr(provider, "wait", lambda seconds: None)
    result = provider.expose_laser("jasper", power_w=5, duration_sec=2)
    assert result["dry_run"] is False
    hw.jasper.set_power.assert_called_once_with(5.0)
    assert [c.args[0] for c in hw.jasper.set_shutter.call_args_list] == [True]
    hw.jasper.close_shutter.assert_called_once()
    assert provider.energized == []

    # A stop during the exposure still closes the shutter.
    from lab_sdk.errors import ProtocolCancelled

    def stopped(_seconds):
        raise ProtocolCancelled("stop")

    monkeypatch.setattr(provider, "wait", stopped)
    with pytest.raises(ProtocolCancelled):
        provider.expose_laser("laser:jasper", duration_sec=2)
    assert hw.jasper.close_shutter.call_count == 2


def test_jasper_exposure_refuses_an_open_shutter_and_dry_run_only_plans(hw):
    provider = ProtocolCapabilityProvider(run_id="p1")
    assert provider.expose_laser("jasper", power_w=5, duration_sec=1, dry_run=True)["dry_run"] is True
    hw.jasper.set_shutter.assert_not_called()
    hw.jasper.get_status.return_value = {"shutter": "OPEN"}
    with pytest.raises(ProtocolError, match="not closed"):
        provider.expose_laser("jasper", power_w=5, duration_sec=1)
    with pytest.raises(ProtocolError, match="Unknown laser"):
        provider.expose_laser("toaster", duration_sec=1)


def test_read_covers_registered_devices(hw, monkeypatch):
    from unittest.mock import Mock
    from devices import service

    adapter = Mock()
    adapter.describe.return_value = {"device_id": "opcua:stage", "state": {"x": 1}}
    registry = Mock()
    registry.get.side_effect = lambda device_id: adapter if device_id == "opcua:stage" else None
    registry.describe_all.return_value = [{"device_id": "opcua:stage"}]
    monkeypatch.setattr(service, "get_registry", lambda: registry)
    provider = ProtocolCapabilityProvider(run_id="p1")
    assert provider.read("opcua:stage")["state"] == {"x": 1}
    assert provider.read("jasper") == {"shutter": "CLOSED"}
    assert provider.read("laser")["is_on"] is False
    assert provider.devices() == [{"device_id": "opcua:stage"}]
    with pytest.raises(ProtocolError, match="Unknown capability"):
        provider.read("nothing")


def test_protocol_end_switches_off_and_releases_everything(hw, safe_actions):
    from automation import protocol_runs
    from services import leases

    provider = ProtocolCapabilityProvider(run_id="p9")
    lease = protocol_runs._hold_declared_devices("p9", {"devices": ["cam2"]})
    provider.set_output("CH2", 3, 0.2)
    provider.laser(True)
    protocol_runs._end_hardware("p9", provider, lease)
    assert set(safe_actions) == {"dc:mp711057:CH2", "laser:808"}
    assert leases.list_leases() == []


def test_controlled_heat_and_calibrate_declare_no_disturbance_unless_asked(monkeypatch):
    # Hardware-test regression: protocols tagged every run with
    # environment_note="agent protocol", so every profile candidate counted as
    # disturbed and could never replace the trusted profile.
    from automation import controller

    monkeypatch.setattr(controller, "device_safety_limits", lambda: {"max_temp_c": 90.0, "max_power_w": 30.0})
    provider = ProtocolCapabilityProvider(run_id="protocol_p")
    configs = []
    monkeypatch.setattr(provider, "_run_controller",
                        lambda cfg, budget, label: configs.append(cfg) or {"status": "completed"})
    monkeypatch.setattr(provider, "_data_quality", lambda result: {})

    provider.controlled_heat(target_c=45, max_power_w=8, ramp_sec=60, hold_sec=30)
    provider.calibrate(power_w=4, duration_sec=60, max_power_w=6)
    assert [cfg["environment_note"] for cfg in configs] == [None, None]

    provider.controlled_heat(target_c=45, max_power_w=8, environment_note="  fan on  ")
    provider.calibrate(power_w=4, duration_sec=60, max_power_w=6, environment_note="door open")
    assert [cfg["environment_note"] for cfg in configs[2:]] == ["fan on", "door open"]
