"""SiLA 2 discovery and reviewed command/property control.

Discovery is read-only.  A verified instrument profile may additionally declare
a small allowlisted set of properties and commands; the adapter then connects
with the generic ``sila2.client.SilaClient`` (which loads the server's feature
definitions at runtime) and calls only those declarations.  No arbitrary
feature, command or argument is exposed, and actuation still needs
``confirm=true`` at the device API.
"""
from __future__ import annotations

import math
import time
from typing import Any, Iterable

from devices.base import Capability, DeviceAdapter


class Sila2DiscoveryError(RuntimeError):
    pass


class Sila2Error(RuntimeError):
    pass


def _property(feature: Any, name: str):
    try:
        attribute = getattr(feature, name)
        value = attribute.get() if hasattr(attribute, "get") else attribute
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        return str(value)
    except Exception:  # noqa: BLE001 - optional metadata must not break discovery
        return None


def discover_sila2(*, timeout: float = 2.0, insecure: bool = True) -> dict:
    """Return SiLA servers found on the local network within ``timeout`` seconds."""
    timeout = max(0.2, min(float(timeout), 10.0))
    try:
        from sila2.discovery import SilaDiscoveryBrowser  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        raise Sila2DiscoveryError(f"SiLA 2 support is not installed (install requirements-optional.txt): {exc}") from exc
    servers = {}
    try:
        with SilaDiscoveryBrowser(insecure=insecure) as browser:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                for client in browser.clients:
                    service = getattr(client, "SiLAService", None)
                    uuid = _property(service, "ServerUUID")
                    key = str(uuid or id(client))
                    if key in servers:
                        continue
                    servers[key] = {
                        "name": _property(service, "ServerName"),
                        "type": _property(service, "ServerType"),
                        "version": _property(service, "ServerVersion"),
                        "uuid": uuid,
                        "features": _property(service, "ImplementedFeatures"),
                    }
                time.sleep(0.1)
    except Sila2DiscoveryError:
        raise
    except Exception as exc:  # noqa: BLE001 - no servers is a normal empty result
        return {"servers": [], "error": str(exc),
                "note": "SiLA discovery returned no servers; control needs a generated feature client"}
    return {
        "servers": list(servers.values()),
        "count": len(servers),
        "note": (
            "discovery only; control requires a verified profile with an allowlisted "
            "SiLA feature/command map"
        ),
    }


class Sila2Session:
    """One-shot generic SiLA client; feature definitions come from the server."""

    def __init__(self, address: str, port: int, *, insecure: bool = True):
        self.address = str(address)
        self.port = int(port)
        self.insecure = bool(insecure)

    def _client(self):
        try:
            from sila2.client import SilaClient  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            raise Sila2Error(f"SiLA 2 support is not installed (install requirements-optional.txt): {exc}") from exc
        try:
            return SilaClient(self.address, self.port, insecure=self.insecure)
        except Exception as exc:  # noqa: BLE001
            raise Sila2Error(f"cannot connect to {self.address}:{self.port}: {exc}") from exc

    def read_property(self, feature: str, prop: str):
        with self._client() as client:
            try:
                return getattr(getattr(client, feature), prop).get()
            except Exception as exc:  # noqa: BLE001
                raise Sila2Error(f"{feature}.{prop} read failed: {exc}") from exc

    def call_command(self, feature: str, command: str, argument: str | None, value):
        with self._client() as client:
            try:
                method = getattr(getattr(client, feature), command)
                response = method(**{argument: value}) if argument else method()
                return str(response)
            except Exception as exc:  # noqa: BLE001
                raise Sila2Error(f"{feature}.{command} failed: {exc}") from exc


class Sila2Adapter(DeviceAdapter):
    adapter = "sila2"
    adapter_version = "1"

    def __init__(self, address: str, port: int, *, commands: dict[str, dict],
                 reads: dict[str, dict] | None = None, stop_command: dict | None = None,
                 kind: str = "instrument", device_id: str | None = None,
                 profile_id: str | None = None, session: Sila2Session | None = None,
                 insecure: bool = True):
        if not commands and not reads:
            raise Sila2Error("SiLA adapter needs at least one declared command or property")
        self.address = address
        self.port = int(port)
        self.commands = dict(commands or {})
        self.reads = dict(reads or {})
        self.stop_command = dict(stop_command or {})
        self.kind = kind
        self.device_id = device_id or f"sila2:{address}:{port}"
        self.profile_id = profile_id
        self.session = session or Sila2Session(address, port, insecure=insecure)

    def capabilities(self) -> Iterable[Capability]:
        yield Capability("read_state", read_only=True)
        for name in self.reads:
            yield Capability(f"read_{name}", read_only=True)
        for name, spec in self.commands.items():
            yield Capability(
                f"write_{name}", unit=spec.get("unit"), read_only=False,
                min=spec.get("min"), max=spec.get("max"),
            )

    def constraints(self) -> dict:
        return {
            "endpoint": f"{self.address}:{self.port}",
            "profile_id": self.profile_id,
            "read_only": not self.commands,
            "execution_allowed": bool(self.commands),
            "write_commands": [f"write_{name}" for name in self.commands],
            "confirmation": "POST /api/devices/{id}/apply requires confirm=true",
        }

    def _read_declared(self) -> dict:
        values = {}
        errors = []
        for name, spec in self.reads.items():
            try:
                values[name] = self.session.read_property(
                    str(spec["feature"]), str(spec["property"])
                )
            except Exception as exc:  # noqa: BLE001
                errors.append({"property": name, "error": str(exc)})
        return {"values": values, "errors": errors}

    def read_state(self, probe: bool = False) -> dict:
        base = {
            "connected": None,
            "probed": False,
            "endpoint": f"{self.address}:{self.port}",
            "profile_id": self.profile_id,
            "read_only": not self.commands,
            "execution_allowed": bool(self.commands),
            "write_commands": [f"write_{name}" for name in self.commands],
        }
        if not probe:
            return base
        return {**base, **self.probe()}

    def probe(self) -> dict:
        result = self._read_declared()
        return {
            "connected": not result["errors"] if self.reads else True,
            "probed": True,
            **result,
        }

    def health(self) -> dict:
        return {
            "connected": None,
            "probed": False,
            "endpoint": f"{self.address}:{self.port}",
            "execution_allowed": bool(self.commands),
        }

    def apply(self, command: str, **kwargs) -> dict:
        if kwargs.get("confirm") is not True:
            raise ValueError("explicit confirm=true is required for SiLA writes")
        name = str(command).removeprefix("write_")
        spec = self.commands.get(name)
        if spec is None:
            raise ValueError(f"{self.device_id} has no approved command '{command}'")
        value = kwargs.get("value")
        if type(value) not in (int, float) or not math.isfinite(float(value)):
            raise ValueError(f"{command} needs a finite numeric value")
        number = float(value)
        low, high = float(spec["min"]), float(spec["max"])
        if not low <= number <= high:
            raise ValueError(f"{command}={number} is outside the approved range [{low}, {high}]")
        response = self.session.call_command(
            str(spec["feature"]), str(spec["command"]),
            spec.get("argument"), number,
        )
        return {
            "status": "success", "device_id": self.device_id,
            "command": f"write_{name}", "value": number, "response": response[:500],
        }

    def stop(self) -> dict:
        spec = self.stop_command
        if not spec:
            return {"status": "noop", "device_id": self.device_id,
                    "reason": "no stop command declared"}
        try:
            response = self.session.call_command(
                str(spec["feature"]), str(spec["command"]),
                spec.get("argument"), spec.get("value", 0),
            )
            return {"status": "stopped", "device_id": self.device_id,
                    "command": spec["command"], "response": response[:500]}
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "device_id": self.device_id,
                    "command": spec.get("command"), "error": str(exc)}


def sila2_adapter_from_profile(profile: dict) -> Sila2Adapter | None:
    transport = profile.get("transport") or {}
    if transport.get("type") != "sila2":
        return None
    address = str(transport.get("address_hint") or "").strip()
    host, _, port = address.rpartition(":")
    if not host or not port.isdigit():
        return None
    settings = transport.get("settings") or {}
    allow_writes = settings.get("allow_writes") is True
    commands = (transport.get("operations") or {}) if allow_writes else {}
    reads = transport.get("properties") or {}
    stop_command = (transport.get("stop_operation") or None) if allow_writes else None
    if not isinstance(commands, dict) or not isinstance(reads, dict):
        return None
    for spec in list(commands.values()) + list(reads.values()):
        if not isinstance(spec, dict) or not spec.get("feature"):
            return None
    for name, spec in commands.items():
        if not spec.get("command") or spec.get("min") is None or spec.get("max") is None:
            return None
        if float(spec["min"]) > float(spec["max"]):
            return None
    if stop_command is not None and (
            not isinstance(stop_command, dict)
            or not stop_command.get("feature") or not stop_command.get("command")):
        return None
    return Sila2Adapter(
        host, int(port), commands=commands, reads=reads,
        stop_command=stop_command if isinstance(stop_command, dict) else None,
        kind=str(profile.get("kind") or "instrument"),
        device_id=f"profile:{profile['profile_id']}",
        profile_id=profile["profile_id"],
        insecure=bool(settings.get("insecure", True)),
    )
