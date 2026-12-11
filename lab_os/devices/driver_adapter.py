"""Adapter for the approved driver block of an instrument profile.

The driver is data, never code.  Approval follows the armed hardware
validation; this adapter executes only the declared, bounded commands through
the profile transport.  Every actuation still needs an explicit
``confirm=True`` from the caller, and no undeclared command or out-of-bounds
value is accepted.  Read-only profiles keep the same read-only behaviour.

``DriverReadOnlyView`` remains as the conservative base class for callers
that deliberately want a probe-only device.
"""
from __future__ import annotations

import math
import re
import time
from typing import Iterable

from devices.base import Capability, DeviceAdapter
from devices.profile_adapter import ProfileBindingError, transport_for_profile
from devices.transport import Transport


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class DriverReadOnlyView(DeviceAdapter):
    adapter = "approved_driver_readonly"
    adapter_version = "1"

    def __init__(self, proposal: dict, profile: dict, *,
                 transport: Transport | None = None):
        if proposal.get("status") != "approved":
            raise ProfileBindingError("only an approved driver proposal can be registered")
        if proposal.get("profile_id") != profile.get("profile_id"):
            raise ProfileBindingError("proposal/profile mismatch")
        if profile.get("status") != "verified":
            raise ProfileBindingError("the underlying instrument profile is not verified")
        if not (proposal.get("transport") or {}).get("address_hint"):
            raise ProfileBindingError("approved proposal has no transport address_hint")
        self.proposal = proposal
        self.profile = profile
        self.device_id = f"driver:{proposal['proposal_id']}"
        self.kind = str(profile.get("kind") or "instrument")
        self._transport = transport
        self._transport_error = None
        self._keep_open = False

    def enable_persistent(self):
        """Keep the transport open between operations (driver runtime only)."""
        self._keep_open = True

    def close_connection(self):
        if self._transport is not None:
            try:
                self._transport.close()
            except Exception:  # noqa: BLE001
                pass

    def _open_transport(self) -> Transport:
        transport, error = self._transport_or_error()
        if transport is None:
            raise ValueError(error or "driver transport is unavailable")
        transport.open()
        return transport

    def _release_transport(self, transport: Transport, *, ok: bool = True):
        if not self._keep_open or not ok:
            try:
                transport.close()
            except Exception:  # noqa: BLE001
                pass

    def _commands(self) -> list[dict]:
        return [
            command for command in self.proposal.get("commands") or []
            if command.get("read_only") and "{" not in str(command.get("request") or "")
        ]

    def capabilities(self) -> Iterable[Capability]:
        capabilities = [Capability("read_state", read_only=True)]
        seen = {"read_state"}
        for item in self.proposal.get("capabilities") or []:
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
        return {
            "proposal_id": self.proposal["proposal_id"],
            "profile_id": self.profile["profile_id"],
            "approved_at": (self.proposal.get("approval") or {}).get("approved_at"),
            "execution_allowed": False,
            "exposed": "read-only commands only",
            "probe": "explicit POST /api/devices/{id}/probe",
        }

    def _transport_or_error(self) -> tuple[Transport | None, str | None]:
        if self._transport is not None:
            return self._transport, None
        if self._transport_error:
            return None, self._transport_error
        try:
            # The proposal owns the transport facts; the profile is the verified
            # authority for identity and limits.
            self._transport = transport_for_profile({"transport": self.proposal["transport"]})
        except Exception as exc:  # noqa: BLE001
            self._transport_error = str(exc)
            return None, self._transport_error
        return self._transport, None

    def read_state(self, probe: bool = False) -> dict:
        base = {
            "connected": None,
            "probed": False,
            "proposal_id": self.proposal["proposal_id"],
            "profile_id": self.profile["profile_id"],
            "kind": self.kind,
            "execution_allowed": False,
            "write_commands_exposed": False,
            "commands": len(self._commands()),
        }
        transport, error = self._transport_or_error()
        if error:
            return {**base, "connected": False, "error": error}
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
        owned_transport = None
        ok = False
        try:
            owned_transport = self._open_transport()
            for command in self._commands()[:20]:
                try:
                    response = owned_transport.query(str(command["request"]), timeout=1.0)
                except Exception as exc:  # noqa: BLE001
                    errors.append({"command": command.get("name"), "error": str(exc)})
                    continue
                response = str(response or "").strip()
                expected = command.get("expected_response")
                matched = True
                if expected:
                    try:
                        matched = bool(re.search(expected, response))
                    except re.error:
                        matched = False
                values[command.get("name")] = {"response": response[:500], "matched": matched}
                if not matched:
                    errors.append({"command": command.get("name"),
                                   "error": "response did not match expected pattern"})
            ok = True
            return {"connected": True, "probed": True, "values": values, "errors": errors}
        except Exception as exc:  # noqa: BLE001
            return {"connected": False, "probed": True, "error": str(exc),
                    "values": values, "errors": errors}
        finally:
            if owned_transport is not None:
                self._release_transport(owned_transport, ok=ok)

    def health(self) -> dict:
        return {
            "connected": None,
            "probed": False,
            "proposal_id": self.proposal["proposal_id"],
            "execution_allowed": False,
        }

    def apply(self, command: str, **kwargs) -> dict:
        raise ValueError(
            f"{self.device_id} is read-only; approved driver execution is not implemented"
        )

    def stop(self) -> dict:
        return {"status": "noop", "device_id": self.device_id, "read_only": True}


class ApprovedDriverAdapter(DriverReadOnlyView):
    """Approved proposal actuator for declared, bounded commands only."""

    adapter = "approved_driver"
    adapter_version = "1"

    def __init__(self, proposal: dict, profile: dict, *,
                 transport: Transport | None = None):
        super().__init__(proposal, profile, transport=transport)
        if proposal.get("execution_allowed") is not True:
            raise ProfileBindingError("approved driver proposal does not allow execution")
        try:
            from instruments.drivers import profile_hash  # noqa: PLC0415
            current_hash = profile_hash(profile)
        except Exception as exc:  # noqa: BLE001
            raise ProfileBindingError(f"cannot verify the driver profile: {exc}") from exc
        if proposal.get("profile_hash") != current_hash:
            raise ProfileBindingError("the instrument profile changed after driver approval")
        self._last_actuation = None
        self._last_stop = None

    def _write_commands(self) -> list[dict]:
        return [
            command for command in self.proposal.get("commands") or []
            if not command.get("read_only")
        ]

    def _write_command(self, name: str) -> dict:
        for command in self._write_commands():
            if command.get("name") == name:
                return command
        raise ValueError(
            f"'{name}' is not an approved actuation command for {self.device_id}"
        )

    def capabilities(self) -> Iterable[Capability]:
        yield from super().capabilities()
        seen = {cap.name for cap in super().capabilities()}
        for item in self.proposal.get("capabilities") or []:
            if item.get("read_only") or item.get("name") in seen:
                continue
            seen.add(item["name"])
            yield Capability(
                item["name"], unit=item.get("unit"), read_only=False,
                min=item.get("min"), max=item.get("max"),
                modes=tuple(item.get("modes") or ()),
            )

    def constraints(self) -> dict:
        return {
            **super().constraints(),
            "execution_allowed": True,
            "write_commands": [command["name"] for command in self._write_commands()],
            "confirmation": "POST /api/devices/{id}/apply requires confirm=true",
        }

    def read_state(self, probe: bool = False) -> dict:
        base = super().read_state(probe=probe)
        return {
            **base,
            "execution_allowed": True,
            "write_commands": [command["name"] for command in self._write_commands()],
            "last_actuation": self._last_actuation,
            "last_stop": self._last_stop,
        }

    def _numeric_value(self, command: dict, value) -> float:
        if type(value) not in (int, float) or not math.isfinite(float(value)):
            raise ValueError(f"{command['name']} needs a finite numeric value")
        number = float(value)
        bounds = command.get("value_bounds") or {}
        low = float(bounds.get("min", 0.0))
        high = float(bounds.get("max", low))
        if number < low or number > high:
            raise ValueError(
                f"{command['name']}={number} is outside the approved range "
                f"[{low}, {high}]"
            )
        limit_key = bounds.get("limit_key")
        if limit_key:
            limit = (self.profile.get("limits") or {}).get(limit_key)
            if limit is None:
                raise ValueError(f"verified profile has no {limit_key}")
            if number > float(limit):
                raise ValueError(
                    f"{command['name']}={number} exceeds profile {limit_key}={limit}"
                )
        return number

    def apply(self, command: str, **kwargs) -> dict:
        if kwargs.get("confirm") is not True:
            raise ValueError("explicit confirm=true is required for driver actuation")
        item = self._write_command(str(command))
        request = str(item.get("request") or "")
        value = kwargs.get("value")
        if "{value}" in request:
            if value is None:
                raise ValueError(f"{command} requires a value")
            number = self._numeric_value(item, value)
            request = request.replace("{value}", str(number))
        expected = item.get("expected_response")
        transport = None
        try:
            transport = self._open_transport()
            if expected:
                response = str(transport.query(request, timeout=1.5) or "").strip()
            else:
                # Write-only SCPI command: do not wait for a reply we do not expect.
                transport.write(request if request.endswith("\n") else request + "\n")
                response = ""
        except Exception as exc:  # noqa: BLE001
            if transport is not None:
                self._release_transport(transport, ok=False)
            self._last_actuation = {
                "command": command, "request": request, "value": value,
                "ok": False, "error": str(exc), "at": _now(),
            }
            raise ValueError(f"{command} failed: {exc}") from exc
        matched = True
        if expected:
            try:
                matched = bool(re.search(expected, response))
            except re.error:
                matched = False
        self._last_actuation = {
            "command": command, "request": request, "value": value,
            "response": response[:500], "ok": matched, "at": _now(),
        }
        if not matched:
            self._release_transport(transport, ok=False)
            raise ValueError(
                f"{command} response did not match the approved pattern: {response!r}"
            )
        self._release_transport(transport, ok=True)
        return {
            "status": "success", "device_id": self.device_id,
            "command": command, "response": response[:500],
        }

    def stop(self) -> dict:
        name = (self.proposal.get("safety") or {}).get("all_off_command")
        if not name:
            return {"status": "noop", "device_id": self.device_id,
                    "reason": "approved proposal has no all_off command"}
        transport = None
        try:
            item = self._write_command(str(name))
            request = str(item.get("request") or "")
            expected = item.get("expected_response")
            transport = self._open_transport()
            if expected:
                response = str(transport.query(request, timeout=1.5) or "").strip()
            else:
                transport.write(request if request.endswith("\n") else request + "\n")
                response = ""
            matched = True
            if expected:
                try:
                    matched = bool(re.search(expected, response))
                except re.error:
                    matched = False
            self._last_stop = {
                "command": name, "response": response[:500], "ok": matched, "at": _now(),
            }
            if not matched:
                self._release_transport(transport, ok=False)
                return {"status": "error", "device_id": self.device_id,
                        "command": name, "response": response[:500],
                        "error": "stop response did not match the approved pattern"}
            self._release_transport(transport, ok=True)
            return {"status": "stopped", "device_id": self.device_id,
                    "command": name, "response": response[:500]}
        except Exception as exc:  # noqa: BLE001
            if transport is not None:
                self._release_transport(transport, ok=False)
            self._last_stop = {
                "command": name, "ok": False, "error": str(exc), "at": _now(),
            }
            return {"status": "error", "device_id": self.device_id,
                    "command": name, "error": str(exc)}


class BoundDriverAdapter(DeviceAdapter):
    """Device-registry view of a driver already owned by the DC runtime.

    ``DriverDcDevice`` keeps one persistent transport open for an active DC
    binding. Registering a second ``ApprovedDriverAdapter`` for the same
    device would open the same serial port again, which Windows refuses
    (exclusive access). This adapter delegates to the DC-owned device instead,
    so one port has exactly one owner.
    """

    kind = "power_supply"
    adapter = "approved_driver"
    adapter_version = "1"

    def __init__(self, device):
        self.device = device
        profile = device.profile
        self.device_id = f"driver:{profile.get('profile_id')}"

    def _driver(self) -> dict:
        return getattr(self.device, "driver", {}) or {}

    def _commands(self) -> list[dict]:
        return list(self._driver().get("commands") or [])

    def _write_commands(self) -> list[str]:
        return [str(item.get("name")) for item in self._commands()
                if not item.get("read_only")]

    def capabilities(self) -> Iterable[Capability]:
        seen = {"read_state"}
        capabilities = [Capability("read_state", read_only=True)]
        for item in self._driver().get("capabilities") or []:
            name = item.get("name")
            if not name or name in seen:
                continue
            seen.add(name)
            capabilities.append(Capability(
                name, unit=item.get("unit"),
                read_only=bool(item.get("read_only")),
                min=item.get("min"), max=item.get("max"),
                modes=tuple(item.get("modes") or ()),
            ))
        return capabilities

    def constraints(self) -> dict:
        driver = self._driver()
        profile = getattr(self.device, "profile", {}) or {}
        return {
            "proposal_id": profile.get("profile_id"),
            "profile_id": profile.get("profile_id"),
            "approved_at": (driver.get("approval") or {}).get("approved_at"),
            "execution_allowed": True,
            "control_eligible": True,
            "owner": "dc_runtime",
            "write_commands": self._write_commands(),
            "confirmation": "POST /api/devices/{id}/apply requires confirm=true",
        }

    def read_state(self) -> dict:
        try:
            state = dict(self.device.get_status(self.device.channel_id))
        except Exception as exc:  # noqa: BLE001
            state = {"connected": False, "error": str(exc)}
        state.setdefault("profile_id", (getattr(self.device, "profile", {}) or {}).get("profile_id"))
        state["execution_allowed"] = True
        state["write_commands_exposed"] = True
        state["control_eligible"] = True
        return state

    def probe(self) -> dict:
        return self.device._probe(force=True)

    def health(self) -> dict:
        state = self.read_state()
        return {"connected": bool(state.get("connected"))}

    def apply(self, command: str, value=None, confirm: bool = False, **_kwargs):
        if confirm is not True:
            raise ValueError("confirm=true is required for actuation")
        if command not in self._write_commands():
            raise ValueError(
                f"'{command}' is not an approved actuation command for {self.device_id}"
            )
        from devices.envelope import check_setpoint  # noqa: PLC0415
        check_setpoint(self.device_id, getattr(self.device, "channel_id", None), command, value)
        return self.device.apply_command(command, value)

    def stop(self) -> dict:
        return {"status": "stopped", "device_id": self.device_id,
                "result": self.device.stop_all()}


def adapters_from_approved_profiles(profiles: Iterable[dict]) -> list[DeviceAdapter]:
    """Build actuator adapters from profiles whose driver is approved."""
    from instruments.drivers import driver_view  # noqa: PLC0415

    adapters = []
    for profile in profiles:
        driver = driver_view(profile)
        if driver is None or driver.get("status") != "approved":
            continue
        if profile.get("status") != "verified":
            continue
        try:
            adapters.append(ApprovedDriverAdapter(driver, profile))
        except ProfileBindingError:
            continue
    return adapters
