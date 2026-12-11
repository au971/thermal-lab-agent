"""In-memory device registry and capability lookup."""
from __future__ import annotations

from typing import Iterable, Optional

from devices.base import DeviceAdapter


class DeviceRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, DeviceAdapter] = {}

    def register(self, adapter: DeviceAdapter, *, replace: bool = False) -> None:
        if not replace and adapter.device_id in self._adapters:
            raise ValueError(f"Device already registered: {adapter.device_id}")
        self._adapters[adapter.device_id] = adapter

    def unregister(self, device_id: str) -> None:
        self._adapters.pop(device_id, None)

    def get(self, device_id: str) -> Optional[DeviceAdapter]:
        return self._adapters.get(device_id)

    def require(self, device_id: str) -> DeviceAdapter:
        adapter = self.get(device_id)
        if adapter is None:
            raise KeyError(f"Unknown device: {device_id}")
        return adapter

    def all(self) -> list[DeviceAdapter]:
        return list(self._adapters.values())

    def describe_all(self, include_state: bool = True) -> list[dict]:
        return [adapter.describe(include_state=include_state) for adapter in self.all()]

    def find(self, *, kind: Optional[str] = None, capability: Optional[str] = None) -> list[DeviceAdapter]:
        matches = []
        for adapter in self.all():
            if kind and adapter.kind != kind:
                continue
            if capability and capability not in {cap.name for cap in adapter.capabilities()}:
                continue
            matches.append(adapter)
        return matches

    def stop_all(self) -> list[dict]:
        return [adapter.stop() for adapter in self.all()]


def create_registry(adapters: Iterable[DeviceAdapter] = ()) -> DeviceRegistry:
    registry = DeviceRegistry()
    for adapter in adapters:
        registry.register(adapter)
    return registry
