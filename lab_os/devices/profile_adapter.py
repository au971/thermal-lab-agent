"""Read-only device adapter backed by a verified InstrumentProfile.

This is the bridge from research knowledge to a queryable device.  It exposes
only ``read_state`` and capabilities the profile explicitly marks read-only;
there is no actuation path here.  Listing devices never opens a port: a probe is
an explicit action, so a verified profile cannot disturb a device that another
process owns.
"""
from __future__ import annotations

import re
from typing import Iterable

from devices.base import Capability, DeviceAdapter
from devices.transport import (
    MemoryTransport,
    SerialTransport,
    TcpTransport,
    Transport,
    VisaTransport,
)


class ProfileBindingError(ValueError):
    pass


def transport_for_profile(profile: dict, *, transport: Transport | None = None) -> Transport:
    if transport is not None:
        return transport
    spec = (profile.get("transport") or {})
    kind = str(spec.get("type") or "unknown").lower()
    address = str(spec.get("address_hint") or "").strip()
    if not address:
        raise ProfileBindingError("profile transport has no address_hint")
    if kind == "serial":
        return SerialTransport(address, baudrate=int(spec.get("baudrate") or 115200))
    if kind == "visa":
        return VisaTransport(address)
    if kind == "tcp":
        host, _, port = address.rpartition(":")
        if not host or not port.isdigit():
            raise ProfileBindingError("TCP address_hint must be host:port")
        return TcpTransport(host, int(port))
    if kind == "memory":
        return MemoryTransport(address)
    raise ProfileBindingError(f"unsupported profile transport '{kind}'")


class ProfileReadOnlyAdapter(DeviceAdapter):
    """Normalized, read-only view over one verified profile."""

    kind = "instrument"
    adapter = "instrument_profile"
    adapter_version = "1"

    def __init__(self, profile: dict, *, transport: Transport | None = None):
        if profile.get("status") != "verified" or not profile.get("verified"):
            raise ProfileBindingError("only a verified instrument profile can be registered")
        self.profile = profile
        self.device_id = f"profile:{profile['profile_id']}"
        self.kind = str(profile.get("kind") or "instrument")
        self._transport = transport
        self._transport_error = None

    def _commands(self) -> list[dict]:
        return [
            command for command in self.profile.get("commands") or []
            if command.get("read_only") and "{" not in str(command.get("request") or "")
        ]

    def capabilities(self) -> Iterable[Capability]:
        capabilities = [Capability("read_state", read_only=True)]
        seen = {"read_state"}
        for item in self.profile.get("capabilities") or []:
            if not item.get("read_only") or item.get("name") in seen:
                continue
            seen.add(item["name"])
            capabilities.append(Capability(
                item["name"], unit=item.get("unit"), read_only=True,
                min=item.get("min"), max=item.get("max"),
                modes=tuple(item.get("modes") or ()),
            ))
        return capabilities

    def constraints(self) -> dict:
        transport = self.profile.get("transport") or {}
        return {
            "profile_id": self.profile["profile_id"],
            "profile_verified_at": self.profile.get("verified_at"),
            "transport": {"type": transport.get("type"), "address_hint": transport.get("address_hint")},
            "actuation_allowed": False,
            "probe": "explicit POST /api/devices/{id}/probe",
        }

    def _transport_or_error(self) -> tuple[Transport | None, str | None]:
        if self._transport is not None:
            return self._transport, None
        if self._transport_error:
            return None, self._transport_error
        try:
            self._transport = transport_for_profile(self.profile)
        except Exception as exc:  # noqa: BLE001 - an unresolvable transport is a state
            self._transport_error = str(exc)
            return None, self._transport_error
        return self._transport, None

    def read_state(self, probe: bool = False) -> dict:
        base = {
            "connected": None,
            "probed": False,
            "profile_id": self.profile["profile_id"],
            "vendor": self.profile.get("vendor"),
            "model": self.profile.get("model"),
            "kind": self.kind,
            "actuation_allowed": False,
            "commands": len(self._commands()),
        }
        transport, error = self._transport_or_error()
        if error:
            base.update({"connected": False, "error": error})
            return base
        if not probe:
            return base
        return {**base, **self.probe()}

    def probe(self) -> dict:
        transport, error = self._transport_or_error()
        if transport is None:
            return {"connected": False, "probed": True, "error": error,
                    "values": {}, "errors": []}
        values = {}
        errors = []
        opened = False
        try:
            transport.open()
            opened = True
            for command in self._commands()[:20]:
                name = command.get("name")
                request = command.get("request")
                try:
                    response = transport.query(str(request), timeout=1.0)
                except Exception as exc:  # noqa: BLE001
                    errors.append({"command": name, "error": str(exc)})
                    continue
                response = str(response or "").strip()
                expected = command.get("expected_response")
                matched = True
                if expected:
                    try:
                        matched = bool(re.search(expected, response))
                    except re.error:
                        matched = False
                values[name] = {"response": response[:500], "matched": matched}
                if not matched:
                    errors.append({"command": name, "error": "response did not match expected pattern"})
            return {
                "connected": True, "probed": True,
                "values": values, "errors": errors,
            }
        except Exception as exc:  # noqa: BLE001 - probe failure is reported, not raised
            return {"connected": False, "probed": True, "error": str(exc),
                    "values": values, "errors": errors}
        finally:
            if opened:
                transport.close()

    def health(self) -> dict:
        state = self.read_state(probe=False)
        return {
            "connected": state.get("connected"),
            "probed": state.get("probed", False),
            "profile_id": self.profile["profile_id"],
            "actuation_allowed": False,
        }

    def apply(self, command: str, **kwargs) -> dict:
        raise ValueError(
            f"{self.device_id} is read-only; approved driver implementation is required"
        )

    def stop(self) -> dict:
        return {"status": "noop", "device_id": self.device_id, "read_only": True}


def adapters_from_profiles(profiles: Iterable[dict]) -> list[ProfileReadOnlyAdapter]:
    adapters = []
    for profile in profiles:
        if profile.get("status") != "verified":
            continue
        try:
            adapters.append(ProfileReadOnlyAdapter(profile))
        except ProfileBindingError:
            continue
    return adapters
