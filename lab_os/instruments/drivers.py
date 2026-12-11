"""Driver state inside an instrument profile.

A profile is the single record for a device.  ``profile["driver"]`` is the
actuation state derived from the profile's verified commands: prepared commands,
hardware-validation evidence, human approval and revocation.  There is no
separate proposal store.

Safety invariants:

* a verified profile is knowledge only (``actuation_allowed`` stays false);
* HIL is armed and mandatory before approval;
* only the prepared, bounded commands are exposed by the approved adapter;
* editing the profile invalidates the derived driver;
* approved records are revoked before deletion.
"""
from __future__ import annotations

import hashlib
import json
import math
import time

from instruments.profiles import LIMIT_KEYS

DRIVER_STATUSES = {
    "proposed", "hardware_validated", "approved", "revoked", "invalidated",
}
HIL_ELIGIBLE = {"proposed", "hardware_validated", "revoked", "invalidated"}

_KNOWLEDGE_KEYS = (
    "vendor", "model", "kind", "display_name", "transport", "protocol",
    "commands", "capabilities", "limits", "safety", "sources", "confidence",
    "unknowns",
)


class DriverError(ValueError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def profile_hash(profile: dict) -> str:
    """Hash the knowledge fields only; lifecycle and evidence are excluded."""
    payload = {key: profile.get(key) for key in _KNOWLEDGE_KEYS}
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value, field: str, limit: int = 300) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise DriverError(f"{field} is too long")
    return text


def driver_status(profile: dict) -> str:
    driver = profile.get("driver") or {}
    return str(driver.get("status") or "")


def driver_view(profile: dict) -> dict | None:
    """Return the proposal-shaped view used by adapters/bindings."""
    driver = profile.get("driver") or {}
    if not driver.get("commands"):
        return None
    capabilities = driver.get("capabilities")
    if capabilities is None:
        capabilities = profile.get("capabilities") or []
    limits = driver.get("limits")
    if limits is None:
        limits = profile.get("limits") or {}
    safety = driver.get("safety")
    if safety is None:
        safety = profile.get("safety") or {}
    return {
        # proposal_id: the same id, under the name adapters and bindings use.
        "proposal_id": profile["profile_id"],
        "profile_id": profile["profile_id"],
        "profile_hash": driver.get("profile_hash") or profile_hash(profile),
        "title": driver.get("title") or profile.get("display_name"),
        "transport": profile.get("transport") or {},
        "commands": driver.get("commands") or [],
        "capabilities": capabilities,
        "limits": limits,
        "safety": safety,
        "status": driver.get("status") or "proposed",
        "hil": driver.get("hil"),
        "approval": driver.get("approval"),
        "revocation": driver.get("revocation"),
        "execution_allowed": driver.get("execution_allowed") is True,
        "created_at": driver.get("created_at"),
        "updated_at": driver.get("updated_at"),
    }


def _normalize_driver_commands(commands: list[dict],
                               capabilities: list[dict] | None = None) -> list[dict]:
    """Repair knowledge-only command flags for actuation.

    A profile may have been written as documentation (all commands read-only)
    or without explicit bounds.  Command names and capabilities are used to
    recover the actuation contract; explicit value_bounds always win.
    """
    caps = {str(item.get("name")): item for item in (capabilities or [])
            if isinstance(item, dict)}
    clean = []
    for item in commands or []:
        if not isinstance(item, dict):
            raise DriverError("commands must be objects")
        command = dict(item)
        name = str(command.get("name") or "")
        if not name:
            raise DriverError("every command needs a name")
        bounds = command.get("value_bounds")
        if bounds is None:
            cap = caps.get(str(command.get("capability") or ""))
            if (cap and cap.get("min") is not None and cap.get("max") is not None
                    and name in {"set_voltage", "set_current"}):
                limit_key = ("max_voltage_v" if name == "set_voltage"
                             else "max_current_a")
                bounds = {"min": cap["min"], "max": cap["max"],
                          "limit_key": limit_key}
                command["value_bounds"] = bounds
        if bounds is not None:
            if not isinstance(bounds, dict):
                raise DriverError(f"{name}.value_bounds must be an object")
            low = bounds.get("min", 0)
            high = bounds.get("max")
            if type(low) not in (int, float) or not math.isfinite(float(low)):
                raise DriverError(f"{name}.value_bounds.min must be finite")
            if type(high) not in (int, float) or not math.isfinite(float(high)):
                raise DriverError(f"{name}.value_bounds.max must be finite")
            if float(high) < float(low):
                raise DriverError(f"{name}.value_bounds.max must be >= min")
            limit_key = str(bounds.get("limit_key") or "")
            if limit_key and limit_key not in LIMIT_KEYS:
                raise DriverError(f"{name}.value_bounds.limit_key is not supported")
            clean_bounds = {"min": float(low), "max": float(high)}
            if limit_key:
                clean_bounds["limit_key"] = limit_key
            command["value_bounds"] = clean_bounds
        actuation_name = name.lower().startswith(("set_", "output_", "write_")) \
            or name.lower() in {"all_off", "stop", "reset"}
        if bounds is not None or actuation_name:
            command["read_only"] = False
        else:
            command["read_only"] = True
        # Profile expected_response values are documentation prose in many
        # profiles ("numeric (live voltage)", "silent ack").  HIL and the
        # adapter must judge the real response, not a prose regex; keep the
        # field on the profile, but do not enforce it in the driver.
        command["expected_response"] = None
        clean.append(command)
    return clean


def prepare_driver(profile: dict, *, status: str = "proposed") -> dict:
    """Build a fresh driver view from the verified profile commands."""
    if profile.get("status") not in {"proposed", "verified"}:
        raise DriverError("this profile cannot be prepared for hardware validation")
    commands = _normalize_driver_commands(
        profile.get("commands") or [], profile.get("capabilities") or [],
    )
    safety = dict(profile.get("safety") or {})
    all_off = str(safety.get("all_off_command") or "").strip()
    if not all_off:
        candidate = next((item["name"] for item in commands
                          if item.get("name") == "all_off"), None)
        if candidate:
            safety["all_off_command"] = candidate
            all_off = candidate
    if not all_off and any(not item.get("read_only") for item in commands):
        raise DriverError(
            "profile.safety.all_off_command is required before hardware validation"
        )
    driver = {
        "proposal_id": profile["profile_id"],
        "profile_id": profile["profile_id"],
        "profile_hash": profile_hash(profile),
        "title": profile.get("display_name"),
        "transport": profile.get("transport") or {},
        "commands": commands,
        "capabilities": profile.get("capabilities") or [],
        "limits": profile.get("limits") or {},
        "safety": safety,
        "status": status,
        "hil": None,
        "approval": None,
        "revocation": None,
        "execution_allowed": False,
        "created_at": _now(),
        "updated_at": _now(),
    }
    failures = [item["detail"] or item["name"]
                for item in declaration_checks(driver, profile) if not item["ok"]]
    if failures:
        raise DriverError("the driver declaration is invalid: " + "; ".join(failures))
    return driver


def declaration_checks(driver: dict, profile: dict) -> list[dict]:
    checks: list[dict] = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": "" if ok else detail})

    check("profile_ready", profile.get("status") in {"proposed", "verified"},
          "the profile must be proposed or verified before hardware validation")
    check("profile_unchanged", driver.get("profile_hash") == profile_hash(profile),
          "the profile changed after the driver was prepared; rerun HIL")
    check("transport_matches",
          (driver.get("transport") or {}).get("type") ==
          (profile.get("transport") or {}).get("type"),
          "driver transport must match the profile")
    check("transport_address", bool((driver.get("transport") or {}).get("address_hint")),
          "profile transport.address_hint is required")

    commands = [item for item in driver.get("commands") or [] if isinstance(item, dict)]
    read_only = [item for item in commands if item.get("read_only")]
    writes = [item for item in commands if not item.get("read_only")]
    check("has_read_only_command", bool(read_only),
          "at least one read-only discovery command is required")
    for command in read_only:
        check(f"read_no_bounds: {command.get('name')}", not command.get("value_bounds"),
              "read-only commands must not carry actuation value_bounds")

    all_off = (driver.get("safety") or {}).get("all_off_command")
    all_off_command = next(
        (item for item in writes if item.get("name") == all_off), None
    )
    if writes:
        check("all_off_declared", all_off_command is not None,
              "actuator drivers must declare a matching all_off_command")
        read_names = {item.get("name") for item in read_only}
        check("actuator_readback",
              bool(read_names & {"read_output", "read_output_state"}),
              "an actuator must declare read_output/read_output_state")
    else:
        check("all_off_not_needed", all_off is None or all_off_command is not None,
              "read-only drivers may omit all_off")

    profile_limits = profile.get("limits") or {}
    driver_limits = driver.get("limits") or {}
    for command in writes:
        if command.get("name") in {all_off, "output_on", "output_off"}:
            continue
        bounds = command.get("value_bounds")
        if not bounds:
            check(f"bounded: {command.get('name')}", False,
                  "every actuation command except all_off needs value_bounds")
            continue
        key = bounds.get("limit_key")
        if not key:
            check(f"bounded: {command.get('name')}", True)
            continue
        limit = profile_limits.get(key)
        if limit is None:
            check(f"bounded: {command.get('name')}", False,
                  f"verified profile has no {key} limit")
            continue
        check(f"bounded: {command.get('name')}", bounds["max"] <= float(limit),
              f"{bounds['max']} exceeds profile {key}={limit}")
        if key in driver_limits:
            check(f"driver_limit: {command.get('name')}",
                  float(driver_limits[key]) <= float(limit),
                  f"driver {key} exceeds profile limit")
    if all_off_command is not None:
        check("all_off_is_write", all_off_command.get("read_only") is False,
              "all_off_command must be an actuation command")
    return checks


def approve_driver(store, profile_id: str, *, confirmed: bool,
                   approved_by: str = "operator", note: str = "") -> dict:
    if confirmed is not True:
        raise DriverError("driver approval requires explicit human confirmation")
    profile = store.require_profile(profile_id)
    if profile.get("status") != "verified":
        raise DriverError("the instrument profile is not verified")
    driver = driver_view(profile)
    if driver is None:
        raise DriverError("this profile has no prepared driver")
    if driver.get("status") != "hardware_validated":
        raise DriverError(
            "approval requires hardware-in-the-loop validation on the real instrument"
        )
    hil = driver.get("hil") or {}
    if hil.get("passed") is not True:
        raise DriverError("the driver has no passing hardware validation")
    if hil.get("simulated"):
        raise DriverError("the hardware validation was simulated; rerun against the real port")
    if hil.get("requires_output_cycle") and hil.get("output_cycle_validated") is not True:
        raise DriverError("the hardware validation did not complete an output-on/off cycle")
    current_hash = profile_hash(profile)
    if driver.get("profile_hash") != current_hash or hil.get("profile_hash") != current_hash:
        raise DriverError("the profile changed after hardware validation; rerun HIL")
    failures = [item["detail"] or item["name"]
                for item in declaration_checks(driver, profile) if not item["ok"]]
    if failures:
        raise DriverError("the driver declaration no longer passes: " + "; ".join(failures))

    stored = profile.get("driver") or {}
    stored["status"] = "approved"
    stored["execution_allowed"] = True
    stored["approval"] = {
        "confirmed": True,
        "approved_by": str(approved_by)[:120],
        "approved_at": _now(),
        "note": str(note)[:500],
    }
    stored["revocation"] = None
    stored["updated_at"] = _now()
    profile["driver"] = stored
    profile["actuation_allowed"] = True
    return store.save_profile(profile)


def revoke_driver(store, profile_id: str, *, revoked_by: str = "operator",
                  note: str = "") -> dict:
    profile = store.require_profile(profile_id)
    driver = profile.get("driver") or {}
    if driver.get("status") != "approved":
        raise DriverError("only an approved driver can be revoked")
    driver["status"] = "revoked"
    driver["execution_allowed"] = False
    driver["revocation"] = {
        "revoked_by": str(revoked_by)[:120],
        "revoked_at": _now(),
        "note": str(note)[:500],
    }
    driver["updated_at"] = _now()
    profile["driver"] = driver
    profile["actuation_allowed"] = False
    profile["status"] = "proposed"
    profile["verified"] = False
    return store.save_profile(profile)


def invalidate_driver(profile: dict) -> dict:
    """Drop actuation authority after a profile edit."""
    driver = profile.get("driver") or {}
    if driver:
        driver["status"] = "invalidated"
        driver["execution_allowed"] = False
        driver["approval"] = None
        driver["updated_at"] = _now()
        profile["driver"] = driver
    profile["actuation_allowed"] = False
    return profile
