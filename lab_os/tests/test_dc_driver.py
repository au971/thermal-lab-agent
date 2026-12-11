from unittest.mock import Mock

import pytest

from devices import dc_driver
from instruments.drivers import profile_hash
from automation.control import runtime as control_runtime


@pytest.fixture(autouse=True)
def no_live_binding_store(monkeypatch):
    class EmptyStore:
        def find_by_device_id(self, device_id):
            return None

        def list_bindings(self, role=None):
            return []

    monkeypatch.setattr(dc_driver, "get_binding_store", lambda: EmptyStore())


def profile():
    return {
        "profile_id": "psu-test",
        "vendor": "Acme",
        "model": "PSU-30-10",
        "display_name": "Acme PSU-30-10",
        "kind": "power_supply",
        "status": "verified",
        "limits": {
            "max_voltage_v": 30.0,
            "max_current_a": 10.0,
            "max_power_w": 300.0,
        },
        "transport": {"type": "serial", "address_hint": "COM99"},
        "safety": {"all_off_command": "all_off"},
    }


def driver(prof=None, *, with_read_output=True):
    prof = prof or profile()
    commands = [
        {"name": "read_voltage", "request": "MEAS:VOLT?", "read_only": True,
         "expected_response": r"[\d.]+"},
        {"name": "read_current", "request": "MEAS:CURR?", "read_only": True,
         "expected_response": r"[\d.]+"},
        {"name": "set_voltage", "request": "VOLT {value}", "read_only": False,
         "value_bounds": {"min": 0, "max": 30, "limit_key": "max_voltage_v"}},
        {"name": "set_current", "request": "CURR {value}", "read_only": False,
         "value_bounds": {"min": 0, "max": 10, "limit_key": "max_current_a"}},
        {"name": "set_output", "request": "OUTP {value}", "read_only": False,
         "value_bounds": {"min": 0, "max": 1}},
        {"name": "all_off", "request": "OUTP 0", "read_only": False},
    ]
    if with_read_output:
        commands.insert(2, {
            "name": "read_output", "request": "OUTP?", "read_only": True,
            "expected_response": r"(0|1|ON|OFF)",
        })
    return {
        "profile_id": prof["profile_id"],
        "proposal_id": prof["profile_id"],
        "profile_hash": profile_hash(prof),
        "title": "Acme PSU",
        "status": "approved",
        "execution_allowed": True,
        "hil": {"passed": True},
        "transport": {"type": "serial", "address_hint": "COM99"},
        "commands": commands,
        "safety": {"all_off_command": "all_off"},
        "capabilities": [],
        "limits": prof["limits"],
    }


def binding(prof=None, drv=None):
    prof = prof or profile()
    drv = drv or driver(prof)
    return dc_driver.driver_binding_candidate(prof, drv)["suggested_binding"]


def test_approved_driver_becomes_a_control_eligible_binding_candidate():
    prof = profile()
    drv = driver(prof)
    candidate = dc_driver.driver_binding_candidate(prof, drv)
    assert candidate["ready"] is True
    assert candidate["control_eligible"] is True
    suggested = candidate["suggested_binding"]
    assert suggested["runtime"] == {
        "type": "driver", "adapter": "driver:psu-test", "profile_id": "psu-test",
    }
    assert suggested["device_id"] == "driver:psu-test"
    assert suggested["channels"][0]["max_voltage_v"] == 30
    assert suggested["channels"][0]["max_current_a"] == 10
    assert suggested["nameplate"]["text"] == "30V/10A/300W"
    assert suggested["control_eligible"] is True


def test_driver_without_full_read_or_write_contract_is_not_ready():
    prof = profile()
    drv = driver(prof, with_read_output=False)
    candidate = dc_driver.driver_binding_candidate(prof, drv)
    assert candidate["ready"] is False
    assert "read-only commands" in candidate["reason"]

    broken = driver(prof)
    broken["commands"] = [item for item in broken["commands"]
                          if item["name"] != "set_current"]
    candidate = dc_driver.driver_binding_candidate(prof, broken)
    assert candidate["ready"] is False
    assert "set_current" in candidate["reason"]


class FakeAdapter:
    def __init__(self, _driver, _profile):
        self.applied = []
        self.stopped = 0
        self.values = {
            "read_voltage": {"response": "5.012", "matched": True},
            "read_current": {"response": "1.004", "matched": True},
            "read_output": {"response": "1", "matched": True},
        }

    def probe(self):
        return {"connected": True, "probed": True, "values": self.values, "errors": []}

    def apply(self, command, value=None, confirm=False):
        assert confirm is True
        self.applied.append((command, value))
        return {"status": "success", "command": command}

    def stop(self):
        self.stopped += 1
        return {"status": "stopped"}


def test_stop_ack_mismatch_is_accepted_when_readback_confirms_off(monkeypatch):
    prof = profile()
    drv = driver(prof)
    bind = binding(prof, drv)

    class MismatchStopAdapter(FakeAdapter):
        def stop(self):
            self.stopped += 1
            return {"status": "error",
                    "error": "stop response did not match the approved pattern"}

    monkeypatch.setattr(dc_driver, "ApprovedDriverAdapter", MismatchStopAdapter)
    device = dc_driver.DriverDcDevice(bind, drv, prof)
    device.adapter.values["read_output"]["response"] = "0"
    result = device.write_channel_params("CH1", 0.0, 0.0, False)
    assert result["status"] == "stopped"
    assert result["verified_by_readback"] is True
    assert device.channel_states["CH1"] is False


def test_driver_candidate_is_blocked_while_builtin_mp_is_bound(monkeypatch):
    class FakeBindingStore:
        def find_by_device_id(self, device_id):
            if device_id == "mp711057":
                return {"device_id": "mp711057", "runtime": {"type": "builtin"}}
            return None

    monkeypatch.setattr(dc_driver, "get_binding_store", lambda: FakeBindingStore())
    conflict = dc_driver.builtin_port_conflict(driver())
    assert "built-in MP711057" in conflict


def test_output_on_command_is_supported_instead_of_numeric_output():
    prof = profile()
    drv = driver(prof)
    drv["commands"] = [item for item in drv["commands"]
                       if item["name"] != "set_output"]
    drv["commands"].append({
        "name": "output_on", "request": "OUTP ON", "read_only": False,
    })
    candidate = dc_driver.driver_binding_candidate(prof, drv)
    assert candidate["ready"] is True
    assert candidate["suggested_binding"]["runtime"]["type"] == "driver"


def test_driver_device_reads_and_sequences_setpoints(monkeypatch):
    prof = profile()
    drv = driver(prof)
    bind = binding(prof, drv)
    monkeypatch.setattr(dc_driver, "ApprovedDriverAdapter", FakeAdapter)
    device = dc_driver.DriverDcDevice(bind, drv, prof)

    voltage, current, on = device.read_hardware_params("CH1")
    assert voltage == "5.012"
    assert current == "1.004"
    assert on is True

    device.write_channel_params("CH1", 12.0, 2.0, True)
    assert device.adapter.applied == [
        ("set_voltage", 12.0), ("set_current", 2.0), ("set_output", 1),
    ]
    assert device.channel_states["CH1"] is True

    device.write_channel_params("CH1", 0.0, 0.0, False)
    assert device.adapter.stopped == 1
    assert device.channel_states["CH1"] is False

    with pytest.raises(ValueError, match="outside the bound"):
        device.write_channel_params("CH1", 31.0, 2.0, True)


def test_driver_control_eligibility_follows_the_hil_evidence():
    from devices.dc_runtime import DriverDcRuntime

    class FakeDevice:
        binding = {"device_id": "driver:psu-test"}
        profile = {"kind": "power_supply"}
        channel_states = {}

        def __init__(self, drv):
            self.driver = drv

    approved = driver()
    assert DriverDcRuntime(FakeDevice(approved)).control_eligible() is True

    legacy = driver()
    legacy["hil"] = {}
    assert DriverDcRuntime(FakeDevice(legacy)).control_eligible() is False

    revoked = driver()
    revoked["status"] = "revoked"
    assert DriverDcRuntime(FakeDevice(revoked)).control_eligible() is False


def test_bound_driver_adapter_delegates_to_the_dc_owned_device():
    from devices.driver_adapter import BoundDriverAdapter

    device = Mock()
    device.profile = {"profile_id": "psu-test", "kind": "power_supply"}
    device.channel_id = "CH1"
    device.driver = {
        "commands": [
            {"name": "read_voltage", "read_only": True},
            {"name": "set_voltage", "read_only": False},
        ],
        "capabilities": [],
        "approval": {"approved_at": "2026-12-01T00:00:00Z"},
    }
    device.get_status.return_value = {"connected": True, "is_on": False}
    device.apply_command.return_value = {"status": "success"}
    device.stop_all.return_value = {"status": "stopped"}

    adapter = BoundDriverAdapter(device)
    assert adapter.device_id == "driver:psu-test"
    assert adapter.constraints()["write_commands"] == ["set_voltage"]
    assert adapter.constraints()["control_eligible"] is True
    assert adapter.read_state()["control_eligible"] is True
    assert adapter.apply("set_voltage", value=5.0, confirm=True) == {"status": "success"}
    device.apply_command.assert_called_once_with("set_voltage", 5.0)
    assert adapter.stop()["result"] == {"status": "stopped"}

    with pytest.raises(ValueError, match="confirm"):
        adapter.apply("set_voltage", value=5.0, confirm=False)
    with pytest.raises(ValueError, match="not an approved actuation command"):
        adapter.apply("read_voltage", confirm=True)


def test_control_limits_come_from_the_bound_driver_channel(monkeypatch):
    from automation import controller

    class FakePower:
        active = "driver:psu-test"

    class Store:
        def find_by_device_id(self, device_id):
            assert device_id == "driver:psu-test"
            return {"channels": [{"max_voltage_v": 30.0, "max_current_a": 3.0}]}

    monkeypatch.setattr(control_runtime, "power_ctrl", FakePower())
    monkeypatch.setattr(dc_driver, "get_binding_store", lambda: Store())
    import devices.bindings as bindings
    monkeypatch.setattr(bindings, "get_binding_store", lambda: Store())

    limits = controller.device_safety_limits()
    assert limits["max_voltage_v"] == 30.0
    assert limits["max_current_a"] == 3.0


def test_removing_the_builtin_mp_binding_releases_and_restores_the_port():
    from core.power_supply import PowerProxy

    spd = Mock()
    mp = Mock()
    proxy = PowerProxy(spd, mp)
    proxy.release_builtin("mp711057")
    mp.release.assert_called_once()
    proxy.restore_builtin("mp711057")
    mp.start_monitor.assert_called_once()

    proxy._binding = lambda device_id=None: None if device_id == "mp711057" else {"device_id": device_id}
    proxy.start_monitor()
    spd.start_monitor.assert_called_once()
    mp.start_monitor.assert_called_once()
    proxy._binding = lambda device_id=None: {"device_id": device_id}
