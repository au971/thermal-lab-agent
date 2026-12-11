"""DC power supply adapter over the existing PowerProxy."""
from __future__ import annotations

from typing import Any

from core.power_supply import power_ctrl
from devices.base import Capability, DeviceAdapter


class PowerProxyAdapter(DeviceAdapter):
    """One normalised power resource backed by the currently active DC supply.

    The proxy already owns hotplug, channel mapping and safety interlocks; this
    adapter only exposes a capability view and a small command vocabulary.
    """

    kind = "power_supply"
    adapter = "power_proxy"
    adapter_version = "1"

    def __init__(self, proxy=power_ctrl, device_id: str = "dc"):
        self.proxy = proxy
        self.device_id = device_id

    def capabilities(self):
        return [
            Capability("set_output", unit=None, min=0.0, modes=("CC", "CV")),
            Capability("read_state", read_only=True),
            Capability("set_protection", unit=None),
        ]

    def constraints(self) -> dict:
        try:
            devices = self.proxy.get_devices()
        except Exception:
            devices = []
        try:
            from devices.bindings import get_binding_store  # noqa: PLC0415
            bound = {row.get("device_id") for row in get_binding_store().list_bindings("dc")}
            devices = [device for device in devices if device.get("id") in bound]
        except Exception:  # noqa: BLE001 - the registry must still describe the proxy
            pass
        return {
            "active_device": getattr(self.proxy, "active", None),
            "devices": [
                {"id": d.get("id"), "name": d.get("name"), "connected": d.get("connected")}
                for d in devices
            ],
            "safety": "output must be off before changing the active device",
        }

    def read_state(self) -> dict:
        try:
            status = self.proxy.get_status("CH1")
        except Exception as exc:
            return {"connected": False, "error": str(exc)}
        if isinstance(status, dict):
            state = dict(status)
        else:
            state = {"value": status}
        state["connected"] = bool(self.proxy.is_connected())
        state["active_device"] = getattr(self.proxy, "active", None)
        return state

    def health(self) -> dict:
        try:
            return {"connected": bool(self.proxy.is_connected()), "active_device": getattr(self.proxy, "active", None)}
        except Exception as exc:
            return {"connected": False, "error": str(exc)}

    def apply(self, command: str, **kwargs: Any) -> dict:
        channel = str(kwargs.get("channel") or "CH1")
        if command in ("set_output", "write"):
            voltage = float(kwargs["voltage"])
            current = float(kwargs["current"])
            is_on = bool(kwargs.get("is_on", True))
            if voltage < 0 or current < 0:
                raise ValueError("voltage and current must be non-negative")
            return self.proxy.write_channel_params(channel, voltage, current, is_on)
        if command in ("output_off", "stop"):
            return {"cut": self.proxy.cut_output(channel), "channel": channel}
        if command == "set_protection":
            return self.proxy.set_protection(kwargs.get("ovp"), kwargs.get("ocp"))
        raise ValueError(f"{self.device_id} does not support command '{command}'")

    def stop(self) -> dict:
        results = []
        for channel in ("CH1", "CH2"):
            try:
                results.append({"channel": channel, "cut": self.proxy.cut_output(channel)})
            except Exception as exc:
                results.append({"channel": channel, "error": str(exc)})
        return {"status": "stopped", "device_id": self.device_id, "results": results}
