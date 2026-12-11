"""Read-only OPC UA device adapter.

Only node reads are exposed.  Writes require a separate reviewed adapter and are
deliberately not implemented here.  The optional ``asyncua`` dependency is
imported lazily so the backend starts cleanly when OPC UA is unused.
"""
from __future__ import annotations

import asyncio
import math
import os
import re
from typing import Iterable

from devices.base import Capability, DeviceAdapter


class OpcUaError(RuntimeError):
    pass


def _capability_name(node_name: str) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", str(node_name).lower()).strip("_")
    return f"read_{name or 'node'}"


class OpcUaSession:
    """One-shot OPC UA session; writes are opt-in on the adapter."""

    def __init__(self, endpoint: str, *, username: str | None = None,
                 password: str | None = None, timeout: float = 5.0):
        if not str(endpoint or "").startswith(("opc.tcp://", "opc.https://")):
            raise OpcUaError("OPC UA endpoint must start with opc.tcp:// or opc.https://")
        self.endpoint = endpoint
        self.username = username
        self.password = password
        self.timeout = timeout

    async def _read(self, nodes: dict[str, str]) -> dict:
        try:
            from asyncua import Client  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            raise OpcUaError(f"OPC UA support is not installed (install requirements-optional.txt): {exc}") from exc
        values = {}
        async with Client(url=self.endpoint, timeout=self.timeout) as client:
            if self.username:
                client.set_user(self.username)
            if self.password:
                client.set_password(self.password)
            for name, node_id in nodes.items():
                node = client.get_node(node_id)
                value = await node.read_value()
                if isinstance(value, (str, int, float, bool)) or value is None:
                    values[name] = value
                else:
                    values[name] = str(value)
        return values

    async def _write(self, values: dict[str, object]) -> dict:
        try:
            from asyncua import Client  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            raise OpcUaError(f"OPC UA support is not installed (install requirements-optional.txt): {exc}") from exc
        written = {}
        async with Client(url=self.endpoint, timeout=self.timeout) as client:
            if self.username:
                client.set_user(self.username)
            if self.password:
                client.set_password(self.password)
            for node_id, value in values.items():
                node = client.get_node(node_id)
                await node.write_value(value)
                written[node_id] = value
        return written

    def read_nodes(self, nodes: dict[str, str]) -> dict:
        return asyncio.run(self._read(nodes))

    def write_nodes(self, values: dict[str, object]) -> dict:
        return asyncio.run(self._write(values))


class OpcUaAdapter(DeviceAdapter):
    kind = "instrument"
    adapter = "opcua_readonly"
    adapter_version = "1"

    def __init__(self, endpoint: str, nodes: dict[str, str], *, kind: str = "instrument",
                 device_id: str | None = None, profile_id: str | None = None,
                 session: OpcUaSession | None = None, username: str | None = None,
                 password: str | None = None, writes: dict[str, dict] | None = None,
                 all_off: dict[str, object] | None = None):
        if not nodes:
            raise OpcUaError("OPC UA adapter needs at least one read-only node")
        self.endpoint = endpoint
        self.nodes = dict(nodes)
        self.writes = dict(writes or {})
        self.all_off = dict(all_off or {})
        for name, spec in self.writes.items():
            if not isinstance(spec, dict) or not spec.get("node_id"):
                raise OpcUaError(f"OPC UA write '{name}' needs a node_id")
            low, high = spec.get("min"), spec.get("max")
            if low is None or high is None or float(low) > float(high):
                raise OpcUaError(f"OPC UA write '{name}' needs a valid min/max range")
        self.kind = kind
        self.device_id = device_id or f"opcua:{endpoint}"
        self.profile_id = profile_id
        self.session = session or OpcUaSession(endpoint, username=username,
                                               password=password)

    def capabilities(self) -> Iterable[Capability]:
        yield Capability("read_state", read_only=True)
        for name in self.nodes:
            yield Capability(_capability_name(name), read_only=True)
        for name, spec in self.writes.items():
            yield Capability(
                f"write_{name}", unit=spec.get("unit"), read_only=False,
                min=spec.get("min"), max=spec.get("max"),
            )

    def constraints(self) -> dict:
        return {
            "endpoint": self.endpoint,
            "nodes": self.nodes,
            "profile_id": self.profile_id,
            "read_only": not self.writes,
            "execution_allowed": bool(self.writes),
            "write_commands_exposed": bool(self.writes),
            "write_nodes": {name: spec["node_id"] for name, spec in self.writes.items()},
            "confirmation": "POST /api/devices/{id}/apply requires confirm=true",
        }

    def read_state(self, probe: bool = False) -> dict:
        base = {
            "connected": None,
            "probed": False,
            "endpoint": self.endpoint,
            "nodes": list(self.nodes),
            "read_only": not self.writes,
            "execution_allowed": bool(self.writes),
            "write_commands": [f"write_{name}" for name in self.writes],
        }
        if not probe:
            return base
        return {**base, **self.probe()}

    def probe(self) -> dict:
        try:
            values = self.session.read_nodes(self.nodes)
        except Exception as exc:  # noqa: BLE001 - probe failure is a state
            return {"connected": False, "probed": True, "error": str(exc), "values": {}}
        return {"connected": True, "probed": True, "values": values, "errors": []}

    def health(self) -> dict:
        return {"connected": None, "probed": False, "read_only": True}

    def apply(self, command: str, **kwargs) -> dict:
        if not self.writes:
            raise ValueError(f"{self.device_id} is read-only; OPC UA writes are not enabled")
        if kwargs.get("confirm") is not True:
            raise ValueError("explicit confirm=true is required for OPC UA writes")
        name = str(command).removeprefix("write_")
        spec = self.writes.get(name)
        if spec is None:
            raise ValueError(f"{self.device_id} has no approved write '{command}'")
        value = kwargs.get("value")
        if type(value) not in (int, float) or not math.isfinite(float(value)):
            raise ValueError(f"{command} needs a finite numeric value")
        number = float(value)
        low, high = float(spec["min"]), float(spec["max"])
        if not low <= number <= high:
            raise ValueError(f"{command}={number} is outside the approved range [{low}, {high}]")
        try:
            self.session.write_nodes({spec["node_id"]: number})
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"{command} failed: {exc}") from exc
        return {
            "status": "success", "device_id": self.device_id,
            "command": f"write_{name}", "node_id": spec["node_id"], "value": number,
        }

    def stop(self) -> dict:
        if not self.all_off:
            return {"status": "noop", "device_id": self.device_id,
                    "reason": "no all_off write declared"}
        try:
            self.session.write_nodes(self.all_off)
            return {"status": "stopped", "device_id": self.device_id,
                    "writes": self.all_off}
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "device_id": self.device_id, "error": str(exc)}


def opcua_adapter_from_profile(profile: dict) -> OpcUaAdapter | None:
    transport = profile.get("transport") or {}
    if transport.get("type") != "opcua":
        return None
    endpoint = str(transport.get("address_hint") or "").strip()
    nodes = transport.get("nodes") or {}
    if not endpoint or not isinstance(nodes, dict) or not nodes:
        return None
    settings = transport.get("settings") or {}
    username = os.getenv(str(settings.get("username_env") or "")) or None
    password = os.getenv(str(settings.get("password_env") or "")) or None
    allow_writes = settings.get("allow_writes") is True
    return OpcUaAdapter(
        endpoint, nodes, kind=str(profile.get("kind") or "instrument"),
        device_id=f"profile:{profile['profile_id']}",
        profile_id=profile["profile_id"],
        username=username,
        password=password,
        writes=transport.get("writes") if allow_writes else None,
        all_off=transport.get("all_off") if allow_writes else None,
    )
