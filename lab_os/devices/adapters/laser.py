"""Laser adapters: the 808 nm on/off module and the Jasper X0."""
from __future__ import annotations

from typing import Any

from core.jasper_controller import jasper_ctrl
from core.laser_controller import laser_ctrl
from devices.base import Capability, DeviceAdapter


class SmallLaserAdapter(DeviceAdapter):
    kind = "laser"
    adapter = "cp2102_laser"
    adapter_version = "1"

    def __init__(self, controller=laser_ctrl, device_id: str = "laser808"):
        self.controller = controller
        self.device_id = device_id

    def capabilities(self):
        return [
            Capability("turn_on"),
            Capability("turn_off"),
            Capability("read_state", read_only=True),
        ]

    def constraints(self) -> dict:
        return {"port": getattr(self.controller, "port", None), "wavelength_nm": 808}

    def read_state(self) -> dict:
        ser = getattr(self.controller, "ser", None)
        return {
            "connected": bool(ser and getattr(ser, "is_open", False)),
            "is_on": bool(getattr(self.controller, "is_on", False)),
            "port": getattr(self.controller, "port", None),
        }

    def health(self) -> dict:
        state = self.read_state()
        return {"connected": bool(state.get("connected")), "is_on": state.get("is_on")}

    def apply(self, command: str, **kwargs: Any) -> dict:
        if command == "turn_on":
            return self.controller.turn_on()
        if command == "turn_off":
            return self.controller.turn_off()
        raise ValueError(f"{self.device_id} does not support command '{command}'")

    def stop(self) -> dict:
        try:
            self.controller.turn_off()
            return {"status": "stopped", "device_id": self.device_id}
        except Exception as exc:
            return {"status": "error", "device_id": self.device_id, "error": str(exc)}


class JasperLaserAdapter(DeviceAdapter):
    kind = "laser"
    adapter = "jasper_x0"
    adapter_version = "1"

    def __init__(self, controller=jasper_ctrl, device_id: str = "jasper"):
        self.controller = controller
        self.device_id = device_id

    def capabilities(self):
        return [
            Capability("get_status", read_only=True),
            Capability("set_shutter", modes=("open", "closed")),
            Capability("set_power", unit="W"),
        ]

    def constraints(self) -> dict:
        return {
            "max_power_w": getattr(self.controller, "max_power_w", None),
            "shutter_open_requires_confirm": True,
            "power_change_requires_closed_shutter": True,
        }

    def read_state(self) -> dict:
        try:
            state = dict(self.controller.get_status() or {})
        except Exception as exc:
            return {"connected": False, "error": str(exc)}
        state["connected"] = bool(self.controller.is_connected())
        return state

    def health(self) -> dict:
        try:
            return {"connected": bool(self.controller.is_connected())}
        except Exception as exc:
            return {"connected": False, "error": str(exc)}

    def apply(self, command: str, **kwargs: Any) -> dict:
        if command == "set_shutter":
            return self.controller.set_shutter(
                bool(kwargs.get("open", kwargs.get("open_shutter", False))),
                confirm=bool(kwargs.get("confirm", False)),
            )
        if command == "set_power":
            return self.controller.set_power(float(kwargs["power_w"]))
        raise ValueError(f"{self.device_id} does not support command '{command}'")

    def stop(self) -> dict:
        try:
            self.controller.close_shutter()
            return {"status": "stopped", "device_id": self.device_id}
        except Exception as exc:
            return {"status": "error", "device_id": self.device_id, "error": str(exc)}
