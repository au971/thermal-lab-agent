"""Device capability contract and adapter base.

The campaign/optimizer/scheduler bind to capabilities, never to a device model.
Concrete adapters (PSU, camera, laser, heater, ...) implement this interface and
live under devices/adapters/. Existing hardware drivers keep their own safety
and hotplug logic; the adapter is a normalizing facade.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class Capability:
    """One thing a device can do, with units and bounds when known."""

    name: str
    unit: Optional[str] = None
    read_only: bool = False
    min: Optional[float] = None
    max: Optional[float] = None
    resolution: Optional[float] = None
    modes: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "unit": self.unit,
            "read_only": self.read_only,
            "min": self.min,
            "max": self.max,
            "resolution": self.resolution,
            "modes": list(self.modes),
        }


class DeviceAdapter(ABC):
    """Normalized facade over one physical/logical device."""

    device_id: str
    kind: str
    adapter: str = "unknown"
    adapter_version: str = "1"

    @abstractmethod
    def capabilities(self) -> Iterable[Capability]:
        raise NotImplementedError

    def constraints(self) -> dict:
        return {}

    @abstractmethod
    def read_state(self) -> dict:
        raise NotImplementedError

    def health(self) -> dict:
        state = self.read_state()
        return {"connected": bool(state.get("connected", True))}

    def apply(self, command: str, **kwargs: Any) -> dict:
        raise ValueError(f"{self.device_id} does not support command '{command}'")

    def stop(self) -> dict:
        """Best-effort safe stop for actuators. No-op for passive devices."""
        return {"status": "noop", "device_id": self.device_id}

    def describe(self, include_state: bool = True, include_health: bool = True) -> dict:
        result = {
            "device_id": self.device_id,
            "kind": self.kind,
            "adapter": self.adapter,
            "adapter_version": self.adapter_version,
            "capabilities": [cap.as_dict() for cap in self.capabilities()],
            "constraints": self.constraints(),
        }
        if include_state:
            try:
                result["state"] = self.read_state()
            except Exception as exc:  # state read must not break discovery
                result["state"] = {"error": str(exc)}
        if include_health:
            try:
                result["health"] = self.health()
            except Exception as exc:
                result["health"] = {"connected": False, "error": str(exc)}
        return result
