from unittest.mock import Mock

import pytest

from core.power_supply import PowerProxy
from devices.bundled import get_manifest, list_manifests
from devices.dc_runtime import Mp711057Runtime, Spd3303cRuntime


class FakeMP:
    def __init__(self):
        self.channel_states = {"MAIN": False}

    def is_connected(self):
        return True

    def read_hardware_params(self, channel="MAIN", verify_output=False):
        return ("5.000", "1.000", self.channel_states["MAIN"])

    def read_power(self):
        return "5.000"

    def read_setpoints(self):
        return ("5.000", "1.000")

    def read_info(self):
        return {"idn": "multicomp pro,MP711057", "firmware": "V5.1.0",
                "scpi_version": "V1.0.0", "error": "0x0000"}

    def write_channel_params(self, channel, voltage, current, is_on):
        self.channel_states["MAIN"] = is_on
        return {"channel": channel, "voltage": voltage, "current": current, "is_on": is_on}

    def cut_output(self, channel="MAIN"):
        self.channel_states["MAIN"] = False
        return True

    def set_protection(self, ovp=None, ocp=None):
        return {"ovp": ovp, "ocp": ocp}

class FakeSPD:
    def __init__(self):
        self.channel_states = {"CH1": False, "CH2": False}

    def is_connected(self):
        return True

    def read_hardware_params(self, channel):
        return ("12.000", "0.500", self.channel_states[channel])

    def read_setpoints(self, channel):
        return ("12.000", "0.500")

    def read_output_state(self, channel, verify_output=False):
        return self.channel_states[channel]

    def write_channel_params(self, channel, voltage, current, is_on):
        self.channel_states[channel] = is_on
        return {"channel": channel, "voltage": voltage, "current": current, "is_on": is_on}

    def cut_output(self, channel):
        self.channel_states[channel] = False
        return True

    def set_protection(self, channel, ovp=None, ocp=None):
        return {"channel": channel, "ovp": ovp, "ocp": ocp}

    def read_info(self):
        return {"idn": "Siglent SPD3303C"}


def test_bundled_manifests_are_read_only_descriptors():
    manifests = {item["adapter"]: item for item in list_manifests()}
    assert set(manifests) == {"mp711057", "spd3303c"}
    mp = manifests["mp711057"]
    assert mp["trust"] == "bundled"
    assert mp["validation"] == "bundled_prevalidated"
    assert mp["nameplate"]["text"] == "30V/10A/300W"
    assert mp["channels"][0]["max_voltage_v"] == 30
    assert mp["control_eligible"] is True
    spd = manifests["spd3303c"]
    assert [channel["id"] for channel in spd["channels"]] == ["CH1", "CH2"]
    assert get_manifest("mp711057")["driver_id"] == "builtin:mp711057"


def test_mp_runtime_maps_the_ui_channel_to_main():
    controller = FakeMP()
    runtime = Mp711057Runtime(controller)
    status = runtime.get_status("CH1")
    assert status["channel"] == "MAIN"
    assert status["voltage"] == "5.000"
    assert runtime.target_channel("CH2") == "MAIN"
    runtime.write_channel_params("CH2", 5, 1, True)
    assert controller.channel_states["MAIN"] is True
    assert runtime.cut_output("CH1") is True
    assert controller.channel_states["MAIN"] is False
    assert runtime.control_eligible() is True


def test_spd_runtime_keeps_the_selected_channel():
    controller = FakeSPD()
    runtime = Spd3303cRuntime(controller)
    status = runtime.get_status("CH2")
    assert status["channel"] == "CH2"
    assert status["voltage"] == "12.000"
    runtime.write_channel_params("CH2", 12, 0.5, True)
    assert controller.channel_states["CH2"] is True
    assert controller.channel_states["CH1"] is False
    assert runtime.target_channel("CH2") == "CH2"


def test_power_proxy_routes_through_the_active_runtime(monkeypatch):
    class FakeStore:
        def find_by_device_id(self, device_id):
            return {
                "device_id": device_id,
                "runtime": {"type": "builtin", "adapter": device_id},
                "control_eligible": True,
            }

    monkeypatch.setattr("devices.bindings.get_binding_store", lambda: FakeStore())
    # Never persist the test selection into the real config.local.json.
    monkeypatch.setattr("core.power_supply.set_config", lambda *args, **kwargs: None)
    mp = FakeMP()
    spd = FakeSPD()
    proxy = PowerProxy(spd, mp)
    proxy.set_active("mp711057")
    assert proxy.get_status("CH1")["channel"] == "MAIN"
    assert proxy.control_eligible() is True
    proxy.set_active("spd3303c")
    assert proxy.get_status("CH2")["channel"] == "CH2"
    assert proxy.is_connected() is True
