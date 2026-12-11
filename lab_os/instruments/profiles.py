"""Structured, human-confirmed instrument profiles.

A profile is *knowledge*, not authority.  It records what an instrument is,
how it is addressed, which commands were observed or documented, and where that
information came from.  A verified profile still has ``actuation_allowed`` set
to false; moving from knowledge to control requires a separate driver proposal
that passes an armed hardware validation and human approval
(``instruments.drivers`` + ``instruments.hil``).

OPC UA and SiLA 2 are structured protocols whose profile may declare an explicit
write map.  That map is only active when the verified profile also sets
``transport.settings.allow_writes=true``; every write is still bounded and needs
``confirm=true`` at the device API.
"""
from __future__ import annotations

import math
import re
import time

from instruments.store import profile_collection

PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _.-]{0,63}$")
TRANSPORT_TYPES = {"serial", "visa", "tcp", "usbtmc", "memory", "opcua", "sila2", "unknown"}
CONFIDENCE = {"low", "medium", "high"}
SOURCE_TYPES = {
    "idn", "datasheet", "manual", "vendor_doc", "web", "user",
    "agent_inference", "catalog",
}
STRONG_SOURCES = {"idn", "datasheet", "manual", "vendor_doc", "catalog"}
LIMIT_KEYS = {
    "min_voltage_v", "max_voltage_v", "min_current_a", "max_current_a",
    "max_power_w", "min_temp_c", "max_temp_c", "max_frequency_hz",
    "min_frequency_hz",
}


class ProfileError(ValueError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _text(value, field: str, max_len: int = 200, required: bool = True) -> str:
    if value is None:
        if required:
            raise ProfileError(f"{field} is required")
        return ""
    if not isinstance(value, str):
        raise ProfileError(f"{field} must be a string")
    value = value.strip()
    if required and not value:
        raise ProfileError(f"{field} is required")
    if len(value) > max_len:
        raise ProfileError(f"{field} is too long (max {max_len})")
    if any(ord(char) < 32 and char not in "\r\n\t" for char in value):
        raise ProfileError(f"{field} contains control characters")
    return value


def _slug(value: str, fallback: str = "instrument") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    slug = slug[:56].strip("-")
    if not slug or not re.match(r"^[a-z0-9]", slug):
        slug = fallback
    return slug


def _number(value, field: str, *, allow_negative: bool = False) -> float:
    if type(value) not in (int, float) or not math.isfinite(float(value)):
        raise ProfileError(f"{field} must be a finite number")
    number = float(value)
    if not allow_negative and number < 0:
        raise ProfileError(f"{field} must not be negative")
    return number


def _mapping(value, field: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProfileError(f"{field} must be an object")
    return value


def _normalise_write_map(raw, field: str) -> dict:
    raw = _mapping(raw, field)
    if len(raw) > 50:
        raise ProfileError(f"{field} must have at most 50 entries")
    clean = {}
    for name, spec in raw.items():
        name = _text(str(name), f"{field} name", 64)
        spec = _mapping(spec, f"{field}.{name}")
        node_id = _text(spec.get("node_id"), f"{field}.{name}.node_id", 300)
        low = _number(spec.get("min"), f"{field}.{name}.min", allow_negative=True)
        high = _number(spec.get("max"), f"{field}.{name}.max", allow_negative=True)
        if high < low:
            raise ProfileError(f"{field}.{name}.max must be >= min")
        clean[name] = {
            "node_id": node_id, "min": low, "max": high,
            "unit": _text(spec.get("unit"), f"{field}.{name}.unit", 32, required=False),
        }
    return clean


def _normalise_all_off(raw) -> dict:
    raw = _mapping(raw, "transport.all_off")
    if len(raw) > 50:
        raise ProfileError("transport.all_off must have at most 50 entries")
    clean = {}
    for node_id, value in raw.items():
        key = _text(str(node_id), "transport.all_off node", 300)
        if type(value) not in (int, float, bool) and not isinstance(value, str):
            raise ProfileError("transport.all_off values must be primitives")
        clean[key] = value
    return clean


def _normalise_sila_operations(raw) -> dict:
    raw = _mapping(raw, "transport.operations")
    if len(raw) > 50:
        raise ProfileError("transport.operations must have at most 50 entries")
    clean = {}
    for name, spec in raw.items():
        name = _text(str(name), "transport.operations name", 64)
        spec = _mapping(spec, f"transport.operations.{name}")
        low = _number(spec.get("min"), f"transport.operations.{name}.min",
                      allow_negative=True)
        high = _number(spec.get("max"), f"transport.operations.{name}.max",
                       allow_negative=True)
        if high < low:
            raise ProfileError(f"transport.operations.{name}.max must be >= min")
        clean[name] = {
            "feature": _text(spec.get("feature"), f"transport.operations.{name}.feature", 120),
            "command": _text(spec.get("command"), f"transport.operations.{name}.command", 120),
            "argument": _text(spec.get("argument"), f"transport.operations.{name}.argument",
                              120, required=False),
            "min": low, "max": high,
            "unit": _text(spec.get("unit"), f"transport.operations.{name}.unit", 32,
                          required=False),
        }
    return clean


def _normalise_sila_properties(raw) -> dict:
    raw = _mapping(raw, "transport.properties")
    if len(raw) > 50:
        raise ProfileError("transport.properties must have at most 50 entries")
    clean = {}
    for name, spec in raw.items():
        name = _text(str(name), "transport.properties name", 64)
        spec = _mapping(spec, f"transport.properties.{name}")
        clean[name] = {
            "feature": _text(spec.get("feature"), f"transport.properties.{name}.feature", 120),
            "property": _text(spec.get("property"), f"transport.properties.{name}.property", 120),
        }
    return clean


def _normalise_sila_stop(raw) -> dict:
    raw = _mapping(raw, "transport.stop_operation")
    if not raw:
        return {}
    return {
        "feature": _text(raw.get("feature"), "transport.stop_operation.feature", 120),
        "command": _text(raw.get("command"), "transport.stop_operation.command", 120),
        "argument": _text(raw.get("argument"), "transport.stop_operation.argument", 120,
                          required=False),
        "value": _number(raw.get("value", 0), "transport.stop_operation.value",
                         allow_negative=True),
    }


def _normalise_transport(raw) -> dict:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ProfileError("transport must be an object")
    kind = str(raw.get("type") or "unknown").strip().lower()
    if kind not in TRANSPORT_TYPES:
        raise ProfileError(f"unsupported transport type '{kind}'")
    settings = raw.get("settings") or {}
    if not isinstance(settings, dict) or len(settings) > 20:
        raise ProfileError("transport.settings must be a small object")
    clean_settings = {}
    for key, value in settings.items():
        key = _text(str(key), "transport.settings key", 60)
        if not isinstance(value, (str, int, float, bool)) or value is None:
            raise ProfileError(f"transport.settings.{key} must be a primitive")
        if isinstance(value, str):
            value = _text(value, f"transport.settings.{key}", 200, required=False)
        clean_settings[key] = value
    baudrate = raw.get("baudrate")
    if baudrate is not None:
        if type(baudrate) is not int or not (300 <= baudrate <= 4_000_000):
            raise ProfileError("transport.baudrate must be an integer between 300 and 4000000")
    nodes = raw.get("nodes") or {}
    if not isinstance(nodes, dict) or len(nodes) > 100:
        raise ProfileError("transport.nodes must be an object with at most 100 entries")
    clean_nodes = {}
    for name, node_id in nodes.items():
        clean_nodes[_text(str(name), "transport.nodes name", 64)] = _text(
            str(node_id), "transport.nodes node id", 300
        )
    writes = _normalise_write_map(raw.get("writes"), "transport.writes") \
        if kind == "opcua" else {}
    all_off = _normalise_all_off(raw.get("all_off")) if kind == "opcua" else {}
    operations = _normalise_sila_operations(raw.get("operations")) \
        if kind == "sila2" else {}
    properties = _normalise_sila_properties(raw.get("properties")) \
        if kind == "sila2" else {}
    stop_operation = _normalise_sila_stop(raw.get("stop_operation")) \
        if kind == "sila2" else {}
    return {
        "type": kind,
        "address_hint": _text(raw.get("address_hint") or raw.get("address"),
                              "transport.address_hint", 200, required=False),
        "baudrate": baudrate,
        "settings": clean_settings,
        "nodes": clean_nodes,
        "writes": writes,
        "all_off": all_off,
        "operations": operations,
        "properties": properties,
        "stop_operation": stop_operation,
    }


def _normalise_commands(raw, capabilities: set[str]) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 100:
        raise ProfileError("commands must be a list of at most 100 entries")
    commands = []
    seen = set()
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ProfileError(f"commands[{index}] must be an object")
        name = _text(item.get("name"), f"commands[{index}].name", 64)
        if not NAME_RE.fullmatch(name):
            raise ProfileError(f"commands[{index}].name is invalid")
        if name.lower() in seen:
            raise ProfileError(f"duplicate command name '{name}'")
        seen.add(name.lower())
        request = _text(item.get("request"), f"commands[{index}].request", 256)
        request = request.rstrip("\r\n")
        if any(char in request for char in ("\r", "\n", "\x00", ";")):
            raise ProfileError(
                f"commands[{index}].request must be one command; chaining/newlines are rejected"
            )
        bounds_raw = item.get("value_bounds")
        bounds = None
        if bounds_raw is not None:
            if not isinstance(bounds_raw, dict):
                raise ProfileError(f"commands[{index}].value_bounds must be an object")
            limit_key = str(bounds_raw.get("limit_key") or "")
            if limit_key and limit_key not in LIMIT_KEYS:
                raise ProfileError(
                    f"commands[{index}].value_bounds.limit_key is not supported"
                )
            low = _number(bounds_raw.get("min", 0), f"commands[{index}].value_bounds.min",
                          allow_negative=limit_key.startswith("min_"))
            high = _number(bounds_raw.get("max"), f"commands[{index}].value_bounds.max",
                           allow_negative=limit_key.startswith("min_"))
            if high < low:
                raise ProfileError(
                    f"commands[{index}].value_bounds.max must be >= min"
                )
            bounds = {"min": low, "max": high}
            if limit_key:
                bounds["limit_key"] = limit_key
        read_only_raw = item.get("read_only")
        if read_only_raw is None:
            actuation = bounds is not None or name.lower().startswith(
                ("set_", "output_", "write_")
            ) or name.lower() in {"all_off", "stop", "reset"}
            read_only = not actuation
        elif isinstance(read_only_raw, bool):
            read_only = read_only_raw
        else:
            raise ProfileError(f"commands[{index}].read_only must be boolean")
        if read_only and bounds is not None:
            raise ProfileError(
                f"commands[{index}].value_bounds is only valid for an actuation command"
            )
        optional = item.get("optional", False)
        if not isinstance(optional, bool):
            raise ProfileError(f"commands[{index}].optional must be boolean")
        expected = item.get("expected_response")
        if expected is not None:
            expected = _text(expected, f"commands[{index}].expected_response", 300)
            try:
                re.compile(expected)
            except re.error as exc:
                raise ProfileError(f"commands[{index}].expected_response is not a regex: {exc}") from exc
        capability = item.get("capability")
        if capability is not None:
            capability = _text(capability, f"commands[{index}].capability", 64)
            if capability not in capabilities:
                raise ProfileError(
                    f"commands[{index}].capability '{capability}' is not declared"
                )
        commands.append({
            "name": name,
            "request": request,
            "read_only": read_only,
            "capability": capability,
            "expected_response": expected,
            "value_bounds": bounds,
            "optional": optional,
            "notes": _text(item.get("notes"), f"commands[{index}].notes",
                           300, required=False),
        })
    return commands


def _normalise_capabilities(raw) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 100:
        raise ProfileError("capabilities must be a list of at most 100 entries")
    capabilities = []
    seen = set()
    for index, item in enumerate(raw, 1):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            raise ProfileError(f"capabilities[{index}] must be an object or string")
        name = _text(item.get("name"), f"capabilities[{index}].name", 64)
        if not CAPABILITY_RE.fullmatch(name):
            raise ProfileError(f"capabilities[{index}].name is invalid")
        if name in seen:
            raise ProfileError(f"duplicate capability '{name}'")
        seen.add(name)
        low = item.get("min")
        high = item.get("max")
        capabilities.append({
            "name": name,
            "unit": _text(item.get("unit"), f"capabilities[{index}].unit",
                          32, required=False) or None,
            "min": None if low is None else _number(low, f"capabilities[{index}].min",
                                                    allow_negative=True),
            "max": None if high is None else _number(high, f"capabilities[{index}].max"),
            "read_only": bool(item.get("read_only", False)),
            "modes": [str(mode)[:40] for mode in (item.get("modes") or [])][:20],
        })
    return capabilities


def _normalise_limits(raw) -> dict:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ProfileError("limits must be an object")
    limits = {}
    for key, value in raw.items():
        if key not in LIMIT_KEYS:
            raise ProfileError(f"unsupported limit '{key}'")
        limits[key] = _number(value, f"limits.{key}", allow_negative=key.startswith("min_"))
    if "min_temp_c" in limits and "max_temp_c" in limits:
        if limits["min_temp_c"] > limits["max_temp_c"]:
            raise ProfileError("limits.min_temp_c must not exceed max_temp_c")
    return limits


def _normalise_sources(raw) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise ProfileError("at least one source is required (document, IDN reply or user note)")
    if len(raw) > 50:
        raise ProfileError("sources must contain at most 50 entries")
    sources = []
    for index, item in enumerate(raw, 1):
        if isinstance(item, str):
            item = {"type": "user", "value": item}
        if not isinstance(item, dict):
            raise ProfileError(f"sources[{index}] must be an object or string")
        kind = str(item.get("type") or "").strip().lower()
        if kind not in SOURCE_TYPES:
            raise ProfileError(f"sources[{index}].type must be one of {sorted(SOURCE_TYPES)}")
        sources.append({
            "type": kind,
            "value": _text(item.get("value"), f"sources[{index}].value", 2000),
            "retrieved_at": _text(item.get("retrieved_at"), f"sources[{index}].retrieved_at",
                                  40, required=False) or _now(),
            "note": _text(item.get("note"), f"sources[{index}].note", 300, required=False),
        })
    return sources


def normalize_profile(payload: dict, *, profile_id: str | None = None,
                      existing: dict | None = None) -> dict:
    if not isinstance(payload, dict):
        raise ProfileError("profile must be an object")
    vendor = _text(payload.get("vendor"), "vendor", 120)
    model = _text(payload.get("model"), "model", 120)
    kind = _text(payload.get("kind"), "kind", 60)
    if not CAPABILITY_RE.fullmatch(kind):
        raise ProfileError("kind must be lowercase with underscores")
    capabilities = _normalise_capabilities(payload.get("capabilities"))
    capability_names = {item["name"] for item in capabilities}
    commands = _normalise_commands(payload.get("commands"), capability_names)
    sources = _normalise_sources(payload.get("sources"))
    confidence = str(payload.get("confidence") or "low").lower()
    if confidence not in CONFIDENCE:
        raise ProfileError(f"confidence must be one of {sorted(CONFIDENCE)}")
    strong = any(source["type"] in STRONG_SOURCES for source in sources)
    non_inference = any(source["type"] != "agent_inference" for source in sources)
    if confidence == "high" and not strong:
        raise ProfileError("high confidence requires an IDN, datasheet, manual or vendor source")
    if confidence == "medium" and not non_inference:
        raise ProfileError("medium confidence requires a non-inference source")

    desired_id = profile_id or payload.get("profile_id")
    if desired_id:
        desired_id = str(desired_id).strip().lower()
        if not PROFILE_ID_RE.fullmatch(desired_id):
            raise ProfileError("profile_id must be lowercase letters, digits, '-' or '_'")
    else:
        desired_id = _slug(f"{vendor}-{model}")
    protocol = _mapping(payload.get("protocol"), "protocol")
    safety = _mapping(payload.get("safety"), "safety")
    driver = _mapping(payload.get("driver"), "driver")
    now = _now()
    created = (existing or {}).get("created_at") or now
    return {
        "schema_version": 1,
        "profile_id": desired_id,
        "vendor": vendor,
        "model": model,
        "kind": kind,
        "display_name": _text(payload.get("display_name"), "display_name",
                              160, required=False) or f"{vendor} {model}".strip(),
        "transport": _normalise_transport(payload.get("transport")),
        "protocol": {
            "language": _text(protocol.get("language"), "protocol.language",
                              40, required=False) or "unknown",
            "notes": _text(protocol.get("notes"), "protocol.notes",
                           1000, required=False),
        },
        "commands": commands,
        "capabilities": capabilities,
        "limits": _normalise_limits(payload.get("limits")),
        "safety": {
            "all_off_command": (
                _text(safety.get("all_off_command"), "safety.all_off_command",
                      64, required=False) or None
            ),
            "notes": [str(note)[:300] for note in (safety.get("notes") or [])][:20],
            "interlocks": [str(item)[:300] for item in (safety.get("interlocks") or [])][:20],
        },
        "sources": sources,
        "confidence": confidence,
        "unknowns": [str(item)[:300] for item in (payload.get("unknowns") or [])][:30],
        "driver": (
            {
                "path": _text(driver.get("path"), "driver.path", 200, required=False) or None,
                "adapter": _text(driver.get("adapter"), "driver.adapter",
                                 120, required=False) or None,
            }
            if driver.get("path") or driver.get("adapter") else None
        ),
        # Driver actuation is added only after armed hardware validation.
        "actuation_allowed": False,
        "verified": False,
        "verified_by": None,
        "verified_at": None,
        "status": "proposed",
        "created_at": created,
        "updated_at": now,
    }


class InstrumentProfileStore:
    def __init__(self, session_factory=None):
        self._items = profile_collection(session_factory)

    def _next_id(self, desired: str) -> str:
        existing = {item["profile_id"] for item in self.list_profiles()}
        if desired not in existing:
            return desired
        for suffix in range(2, 1000):
            candidate = f"{desired}-{suffix}"
            if candidate not in existing:
                return candidate
        raise ProfileError("could not allocate a unique profile_id")

    def list_profiles(self, *, status: str | None = None) -> list[dict]:
        items = self._items.list()
        if status:
            items = [item for item in items if item.get("status") == status]
        return sorted(items, key=lambda item: item.get("updated_at", ""), reverse=True)

    def get_profile(self, profile_id: str) -> dict | None:
        return self._items.get(profile_id)

    def save_profile(self, profile: dict) -> dict:
        profile["updated_at"] = _now()
        return self._items.put(profile)

    def require_profile(self, profile_id: str) -> dict:
        item = self.get_profile(profile_id)
        if item is None:
            raise KeyError(f"Unknown instrument profile: {profile_id}")
        return item

    def upsert_profile(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ProfileError("profile must be an object")
        requested = payload.get("profile_id")
        existing = self.get_profile(requested) if requested else None
        profile_id = existing["profile_id"] if existing else self._next_id(
            _slug(f"{payload.get('vendor', '')}-{payload.get('model', '')}")
        )
        profile = normalize_profile(payload, profile_id=profile_id, existing=existing)
        if existing:
            profile["created_at"] = existing.get("created_at") or profile["created_at"]
        return self._items.put(profile)

    def verify_profile(self, profile_id: str, *, confirmed: bool,
                       verified_by: str = "operator", note: str = "") -> dict:
        if confirmed is not True:
            raise ProfileError("verification requires explicit human confirmation")
        profile = self.require_profile(profile_id)
        if profile.get("status") == "rejected":
            raise ProfileError("a rejected profile must be edited and resubmitted before verification")
        now = _now()
        profile["verified"] = True
        profile["verified_by"] = _text(verified_by, "verified_by", 120)
        profile["verified_at"] = now
        profile["status"] = "verified"
        profile["verification_note"] = _text(note, "note", 500, required=False)
        profile.pop("revocation", None)
        profile["updated_at"] = now
        profile["actuation_allowed"] = False
        return self._items.put(profile)

    def revoke_profile(self, profile_id: str, *, revoked_by: str = "operator",
                       note: str = "") -> dict:
        """Withdraw verification while keeping the profile record for audit."""
        profile = self.require_profile(profile_id)
        if profile.get("status") != "verified":
            raise ProfileError("only a verified profile can be revoked")
        now = _now()
        profile["status"] = "revoked"
        profile["verified"] = False
        profile["revocation"] = {
            "revoked_by": _text(revoked_by, "revoked_by", 120),
            "revoked_at": now,
            "note": _text(note, "note", 500, required=False),
        }
        driver = profile.get("driver") or {}
        if driver.get("status") in {"hardware_validated", "approved"}:
            driver["status"] = "revoked"
            driver["execution_allowed"] = False
            driver.setdefault("revocation", profile["revocation"])
            profile["driver"] = driver
        profile["updated_at"] = now
        profile["actuation_allowed"] = False
        return self._items.put(profile)

    def delete_profile(self, profile_id: str) -> bool:
        profile = self.require_profile(profile_id)
        if profile.get("status") == "verified":
            raise ProfileError("verified profiles are kept for audit and cannot be deleted")
        return self._items.delete(profile_id)

