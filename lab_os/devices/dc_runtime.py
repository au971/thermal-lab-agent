"""Unified DC runtime contract for built-in and declarative supplies.

The binding layer selects a runtime. The trusted built-in runtimes wrap the
existing Python controllers (hotplug, safety and transport stay there), while
the declarative runtime wraps an approved driver. PowerProxy delegates its
public methods to this contract instead of branching on the device model.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from devices.bundled import require_manifest
from devices.dc_driver import device_for_binding


class DcRuntimeError(RuntimeError):
    pass


class DcRuntime(ABC):
    device_id: str
    adapter: str
    kind = "power_supply"

    @property
    @abstractmethod
    def channel_states(self) -> dict[str, bool]:
        raise NotImplementedError

    @abstractmethod
    def target_channel(self, channel: str) -> str:
        raise NotImplementedError

    @abstractmethod
    def is_connected(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def read_hardware_params(self, channel: str):
        raise NotImplementedError

    @abstractmethod
    def read_verified_hardware_params(self, channel: str):
        raise NotImplementedError

    @abstractmethod
    def get_status(self, channel: str) -> dict:
        raise NotImplementedError

    @abstractmethod
    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        raise NotImplementedError

    @abstractmethod
    def cut_output(self, channel: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def set_protection(self, ovp=None, ocp=None):
        raise NotImplementedError

    @abstractmethod
    def read_info(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def control_eligible(self) -> bool:
        raise NotImplementedError

    def close(self):
        """Release runtime-owned resources (declarative transports)."""


class Mp711057Runtime(DcRuntime):
    adapter = "mp711057"

    def __init__(self, controller):
        self.controller = controller
        self.device_id = "mp711057"
        self.manifest = require_manifest(self.adapter)

    @property
    def channel_states(self):
        return self.controller.channel_states

    def target_channel(self, channel: str) -> str:
        return "MAIN"

    def is_connected(self) -> bool:
        return self.controller.is_connected()

    def read_hardware_params(self, channel: str = "CH1"):
        return self.controller.read_hardware_params("MAIN")

    def read_verified_hardware_params(self, channel: str = "CH1"):
        return self.controller.read_hardware_params("MAIN", verify_output=True)

    def get_status(self, channel: str = "CH1") -> dict:
        dev = self.controller
        if not dev.is_connected():
            return {
                "device": self.device_id, "channel": "MAIN", "voltage": "0.00",
                "current": "0.00", "power": "0.00", "voltage_set": "", "current_set": "",
                "is_on": False, "is_connected": False, "expected_off": False,
            }
        voltage, current, is_on = dev.read_hardware_params("MAIN")
        try:
            power = dev.read_power()
        except Exception:  # noqa: BLE001
            power = "0.000"
        try:
            voltage_set, current_set = dev.read_setpoints()
        except Exception:  # noqa: BLE001
            voltage_set, current_set = "", ""
        info = dev.read_info()
        return {
            "device": self.device_id, "channel": "MAIN",
            "voltage": voltage, "current": current, "power": power,
            "voltage_set": voltage_set, "current_set": current_set,
            "is_on": is_on, "is_connected": True,
            "idn": info.get("idn", ""), "firmware": info.get("firmware", ""),
            "scpi_version": info.get("scpi_version", ""), "error": info.get("error", ""),
            "ovp": info.get("ovp"), "ocp": info.get("ocp"),
        }

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        return self.controller.write_channel_params("MAIN", voltage, current, is_on)

    def cut_output(self, channel: str = "CH1") -> bool:
        return self.controller.cut_output("MAIN")

    def set_protection(self, ovp=None, ocp=None):
        return self.controller.set_protection(ovp, ocp)

    def read_info(self) -> dict:
        return self.controller.read_info()

    def control_eligible(self) -> bool:
        return bool(self.manifest.get("control_eligible"))


class Spd3303cRuntime(DcRuntime):
    adapter = "spd3303c"

    def __init__(self, controller):
        self.controller = controller
        self.device_id = "spd3303c"
        self.manifest = require_manifest(self.adapter)

    @property
    def channel_states(self):
        return self.controller.channel_states

    def target_channel(self, channel: str) -> str:
        return channel

    def is_connected(self) -> bool:
        return self.controller.is_connected()

    def read_hardware_params(self, channel: str = "CH1"):
        return self.controller.read_hardware_params(channel)

    def read_verified_hardware_params(self, channel: str = "CH1"):
        voltage, current, _ = self.controller.read_hardware_params(channel)
        return voltage, current, self.controller.read_output_state(channel, verify_output=True)

    def get_status(self, channel: str = "CH1") -> dict:
        dev = self.controller
        if not dev.is_connected():
            return {
                "device": self.device_id, "channel": channel, "voltage": "0.00",
                "current": "0.00", "power": None, "is_on": False,
                "is_connected": False, "expected_off": False,
            }
        voltage, current, is_on = dev.read_hardware_params(channel)
        try:
            voltage_set, current_set = dev.read_setpoints(channel)
        except Exception:  # noqa: BLE001
            voltage_set, current_set = "", ""
        return {
            "device": self.device_id, "channel": channel,
            "voltage": voltage, "current": current, "power": None,
            "voltage_set": voltage_set, "current_set": current_set,
            "is_on": is_on, "is_connected": True,
        }

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        return self.controller.write_channel_params(channel, voltage, current, is_on)

    def cut_output(self, channel: str) -> bool:
        return self.controller.cut_output(channel)

    def set_protection(self, ovp=None, ocp=None):
        return self.controller.set_protection("CH1", ovp, ocp)

    def read_info(self) -> dict:
        return self.controller.read_info()

    def control_eligible(self) -> bool:
        return bool(self.manifest.get("control_eligible"))


class DriverDcRuntime(DcRuntime):
    def __init__(self, device):
        self.device = device
        self.device_id = device.binding["device_id"]
        self.adapter = self.device_id
        self.kind = str(device.profile.get("kind") or "power_supply")

    @property
    def channel_states(self):
        return self.device.channel_states

    def target_channel(self, channel: str) -> str:
        return self.device.channel_id

    def is_connected(self) -> bool:
        return self.device.is_connected()

    def read_hardware_params(self, channel: str = "CH1"):
        return self.device.read_hardware_params(self.device.channel_id)

    def read_verified_hardware_params(self, channel: str = "CH1"):
        return self.device.read_verified_hardware_params(self.device.channel_id)

    def get_status(self, channel: str) -> dict:
        return self.device.get_status(self.device.channel_id)

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        return self.device.write_channel_params(self.device.channel_id, voltage, current, is_on)

    def cut_output(self, channel: str) -> bool:
        return self.device.cut_output(self.device.channel_id)

    def set_protection(self, ovp=None, ocp=None):
        return self.device.set_protection(ovp, ocp)

    def read_info(self) -> dict:
        return self.device.read_info()

    def control_eligible(self) -> bool:
        # An approved driver has passed its armed HIL and is bound with a fresh
        # profile hash, so it is as eligible for closed-loop control as a
        # built-in runtime. Legacy approvals without evidence stay ineligible.
        from devices.dc_driver import driver_control_eligible  # noqa: PLC0415
        return driver_control_eligible(getattr(self.device, "driver", None))

    def close(self):
        self.device.close()


def builtin_runtime(adapter: str, proxy) -> DcRuntime:
    adapter = str(adapter)
    if adapter == "mp711057":
        return Mp711057Runtime(proxy.mp)
    if adapter == "spd3303c":
        return Spd3303cRuntime(proxy.spd)
    raise DcRuntimeError(f"unknown built-in DC runtime: {adapter}")


def runtime_for_binding(binding: dict, proxy) -> DcRuntime:
    runtime = binding.get("runtime") or {}
    kind = runtime.get("type")
    if kind == "builtin":
        return builtin_runtime(runtime.get("adapter"), proxy)
    if kind == "driver":
        return DriverDcRuntime(device_for_binding(binding))
    raise DcRuntimeError(f"unsupported DC runtime: {kind}")


def runtime_for_device(device_id: str, proxy, binding: dict | None = None) -> DcRuntime:
    if binding is None:
        from devices.bindings import get_binding_store  # noqa: PLC0415
        binding = get_binding_store().find_by_device_id(device_id)
    if binding is None:
        raise DcRuntimeError(f"unknown DC device: {device_id}")
    return runtime_for_binding(binding, proxy)
