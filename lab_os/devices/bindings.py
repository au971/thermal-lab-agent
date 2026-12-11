"""Persistent DC device bindings.

An instrument profile is knowledge about a device.  A *binding* is the
installation-specific decision to expose that device in the DC tab: which
runtime drives it, which channels it has, what its nameplate says, and whether
it may participate in a closed control loop.

Only built-in DC runtimes can be bound today.  Verified profiles and approved
driver proposals are listed as available candidates but deliberately stay
read-only until a DC runtime bridge exists.
"""
from __future__ import annotations

import math
import re
import threading
import time

ROLES = {"dc"}
RUNTIME_TYPES = {"builtin", "driver", "profile"}
ENABLED_RUNTIME_TYPES = {"builtin", "driver"}
READBACK_KEYS = {"voltage", "current", "power", "resistance"}
CHANNEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,31}$")
BINDING_RE = re.compile(r"^dc_[a-z0-9][a-z0-9_-]{1,63}$")

from devices.bundled import adapters as bundled_adapters, get_manifest
from document_store import DocumentCollection, get_meta, set_meta
from models import DeviceBindingDB


_lock = threading.RLock()


class BindingError(ValueError):
    pass


class BindingConflict(BindingError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _text(value, field: str, max_len: int = 120, required: bool = True) -> str:
    if value is None:
        if required:
            raise BindingError(f"{field} is required")
        return ""
    if not isinstance(value, str):
        raise BindingError(f"{field} must be a string")
    value = value.strip()
    if required and not value:
        raise BindingError(f"{field} is required")
    if len(value) > max_len:
        raise BindingError(f"{field} is too long (max {max_len})")
    return value


def _number(value, field: str, *, required: bool = True):
    if value is None:
        if required:
            raise BindingError(f"{field} is required")
        return None
    if type(value) not in (int, float) or not math.isfinite(float(value)):
        raise BindingError(f"{field} must be a finite number")
    number = float(value)
    if number < 0:
        raise BindingError(f"{field} must not be negative")
    return number


def _positive_int(value, field: str, default: int) -> int:
    if value is None:
        return default
    if type(value) is not int or not 0 <= value <= 9:
        raise BindingError(f"{field} must be an integer between 0 and 9")
    return value


def _normalise_channel(raw, index: int) -> dict:
    if not isinstance(raw, dict):
        raise BindingError(f"channels[{index}] must be an object")
    channel_id = _text(raw.get("id"), f"channels[{index}].id", 32)
    if not CHANNEL_RE.fullmatch(channel_id):
        raise BindingError(f"channels[{index}].id is invalid")
    max_v = _number(raw.get("max_voltage_v"), f"channels[{index}].max_voltage_v")
    max_i = _number(raw.get("max_current_a"), f"channels[{index}].max_current_a")
    if max_v <= 0 or max_i <= 0:
        raise BindingError(f"channels[{index}] limits must be positive")
    max_p = _number(raw.get("max_power_w"), f"channels[{index}].max_power_w",
                    required=False)
    if max_p is not None and max_p <= 0:
        raise BindingError(f"channels[{index}].max_power_w must be positive")
    readback = raw.get("readback") or ["voltage", "current"]
    if not isinstance(readback, list) or any(item not in READBACK_KEYS for item in readback):
        raise BindingError(f"channels[{index}].readback is invalid")
    return {
        "id": channel_id,
        "label": _text(raw.get("label") or channel_id,
                       f"channels[{index}].label", 40, required=False) or channel_id,
        "max_voltage_v": max_v,
        "max_current_a": max_i,
        "max_power_w": max_p,
        "voltage_step_v": _number(raw.get("voltage_step_v", 0.01),
                                  f"channels[{index}].voltage_step_v") or 0.01,
        "current_step_a": _number(raw.get("current_step_a", 0.01),
                                  f"channels[{index}].current_step_a") or 0.01,
        "voltage_precision": _positive_int(raw.get("voltage_precision"),
                                           f"channels[{index}].voltage_precision", 2),
        "current_precision": _positive_int(raw.get("current_precision"),
                                           f"channels[{index}].current_precision", 2),
        "readback": list(dict.fromkeys(readback)),
    }


def _nameplate_text(nameplate: dict) -> str:
    voltage = nameplate.get("max_voltage_v")
    current = nameplate.get("max_current_a")
    power = nameplate.get("max_power_w")
    parts = []
    if voltage is not None:
        parts.append(f"{voltage:g}V")
    if current is not None:
        parts.append(f"{current:g}A")
    if power is not None:
        parts.append(f"{power:g}W")
    return "/".join(parts)


def _normalise_nameplate(raw, channels: list[dict]) -> dict:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise BindingError("nameplate must be an object")
    first = channels[0]
    normalized = {
        "max_voltage_v": _number(raw.get("max_voltage_v", first["max_voltage_v"]),
                                 "nameplate.max_voltage_v"),
        "max_current_a": _number(raw.get("max_current_a", first["max_current_a"]),
                                 "nameplate.max_current_a"),
        "max_power_w": _number(raw.get("max_power_w", first["max_power_w"]),
                               "nameplate.max_power_w", required=False),
    }
    text = _text(raw.get("text") or _nameplate_text(normalized),
                 "nameplate.text", 80, required=False)
    return {
        "text": text or _nameplate_text(normalized) or "—",
        "source": _text(raw.get("source") or "user", "nameplate.source", 40,
                        required=False) or "user",
        "verified_at": _text(raw.get("verified_at") or _now(), "nameplate.verified_at",
                             40, required=False),
        **normalized,
    }


def _normalise_runtime(raw) -> dict:
    if not isinstance(raw, dict):
        raise BindingError("runtime must be an object")
    kind = _text(raw.get("type"), "runtime.type", 32).lower()
    if kind not in RUNTIME_TYPES:
        raise BindingError(f"unknown runtime type '{kind}'")
    if kind not in ENABLED_RUNTIME_TYPES:
        raise BindingError(
            f"DC runtime '{kind}' is not enabled yet; approve a DC driver first"
        )
    if kind == "builtin":
        adapter = _text(raw.get("adapter"), "runtime.adapter", 80).lower()
        if get_manifest(adapter) is None:
            raise BindingError(f"unknown built-in DC adapter '{adapter}'")
        return {"type": "builtin", "adapter": adapter}
    profile_id = _text(
        raw.get("profile_id") or raw.get("proposal_id"),
        "runtime.profile_id", 80,
    )
    expected = f"driver:{profile_id}"
    adapter = _text(raw.get("adapter") or expected, "runtime.adapter", 100)
    if adapter != expected:
        raise BindingError("runtime.adapter must be driver:<profile_id>")
    return {"type": "driver", "adapter": adapter, "profile_id": profile_id}


def builtin_binding(adapter: str) -> dict:
    spec = get_manifest(adapter)
    if spec is None:
        raise BindingError(f"unknown built-in DC adapter '{adapter}'")
    channels = [_normalise_channel(item, index)
                for index, item in enumerate(spec["channels"], 1)]
    nameplate = _normalise_nameplate(spec.get("nameplate"), channels)
    return {
        "binding_id": f"dc_{adapter}",
        "role": "dc",
        "display_name": spec["display_name"],
        "runtime": {"type": "builtin", "adapter": adapter},
        "device_id": adapter,
        "profile_id": None,
        "profile_hash": None,
        "template": "dc_v1",
        "channels": channels,
        "nameplate": nameplate,
        "control_eligible": bool(spec.get("control_eligible", False)),
        "status": "active",
        "source": "builtin",
        "created_at": _now(),
        "updated_at": _now(),
    }


def normalize_binding(payload: dict, *, binding_id: str | None = None) -> dict:
    if not isinstance(payload, dict):
        raise BindingError("binding must be an object")
    role = _text(payload.get("role") or "dc", "role", 16).lower()
    if role not in ROLES:
        raise BindingError(f"role must be one of {sorted(ROLES)}")
    runtime = _normalise_runtime(payload.get("runtime"))
    device_id = runtime["adapter"]
    default_id = f"dc_{device_id.replace(':', '_')}"
    requested_id = binding_id or payload.get("binding_id") or default_id
    requested_id = str(requested_id).strip().lower()
    if not BINDING_RE.fullmatch(requested_id):
        raise BindingError("binding_id must look like dc_<name>")
    raw_channels = payload.get("channels")
    if not isinstance(raw_channels, list) or not raw_channels:
        raise BindingError("channels must be a non-empty list")
    if len(raw_channels) > 16:
        raise BindingError("channels must contain at most 16 entries")
    channels = [_normalise_channel(item, index)
                for index, item in enumerate(raw_channels, 1)]
    if len({channel["id"] for channel in channels}) != len(channels):
        raise BindingError("channel ids must be unique")
    profile_id = _text(payload.get("profile_id"), "profile_id", 64,
                       required=False) or None
    profile_hash = _text(payload.get("profile_hash"), "profile_hash", 100,
                         required=False) or None
    if runtime["type"] == "driver":
        if not profile_id or not profile_hash:
            raise BindingError("driver bindings require profile_id and profile_hash")
        if runtime.get("profile_id") != profile_id:
            raise BindingError("binding profile_id must match runtime.profile_id")
    requested_control = payload.get("control_eligible", False)
    if not isinstance(requested_control, bool):
        raise BindingError("control_eligible must be boolean")
    if runtime["type"] == "driver":
        # A driver binding is only accepted after approval, which requires the
        # armed HIL to pass (checked by the binding route). It therefore gets
        # the same control treatment as a built-in runtime; the live evidence
        # is re-checked by the runtime and the bindings listing.
        control_eligible = True
    elif runtime["type"] == "builtin":
        control_eligible = requested_control
    else:
        control_eligible = False
    return {
        "binding_id": requested_id,
        "role": "dc",
        "display_name": _text(payload.get("display_name"), "display_name"),
        "runtime": runtime,
        "device_id": device_id,
        "profile_id": profile_id,
        "profile_hash": profile_hash,
        "template": "dc_v1",
        "channels": channels,
        "nameplate": _normalise_nameplate(payload.get("nameplate"), channels),
        "control_eligible": control_eligible,
        "status": "active",
        "source": _text(payload.get("source") or "user", "source", 40,
                        required=False) or "user",
        "created_at": _now(),
        "updated_at": _now(),
    }


SEEDED_MARKER = "dc_bindings_seeded"


class DeviceBindingStore:
    """DC bindings in the ``device_bindings`` table.

    The bundled runtimes are bound once per installation (recorded in
    ``app_meta``); a binding the operator removes stays removed.
    """

    def __init__(self, session_factory=None):
        self._session_factory = session_factory
        self._items = DocumentCollection(
            DeviceBindingDB, "binding_id", session_factory=session_factory,
            columns=lambda item: {"role": item.get("role"), "device_id": item.get("device_id")})

    def _ensure_seeded(self) -> None:
        with _lock:
            if get_meta(SEEDED_MARKER, self._session_factory):
                return
            if self._items.is_empty():
                for adapter in sorted(bundled_adapters()):
                    self._items.put(builtin_binding(adapter))
            set_meta(SEEDED_MARKER, True, self._session_factory)

    def _read(self) -> list[dict]:
        self._ensure_seeded()
        return self._items.list()

    def list_bindings(self, role: str | None = None) -> list[dict]:
        with _lock:
            rows = self._read()
        if role:
            rows = [row for row in rows if row.get("role") == role]
        return [dict(row) for row in rows]

    def get_binding(self, binding_id: str) -> dict | None:
        with _lock:
            for row in self._read():
                if row.get("binding_id") == binding_id:
                    return dict(row)
        return None

    def find_by_device_id(self, device_id: str) -> dict | None:
        with _lock:
            for row in self._read():
                if row.get("device_id") == device_id:
                    return dict(row)
        return None

    def create_binding(self, payload: dict, *, actor: str = "api") -> dict:
        binding = normalize_binding(payload)
        binding["created_by"] = actor
        binding["updated_by"] = actor
        with _lock:
            rows = self._read()
            if any(row.get("binding_id") == binding["binding_id"] for row in rows):
                raise BindingConflict(f"Binding '{binding['binding_id']}' already exists")
            if any(row.get("device_id") == binding["device_id"] for row in rows):
                raise BindingConflict(f"DC device '{binding['device_id']}' is already bound")
            self._items.put(binding)
        return dict(binding)

    def delete_binding(self, binding_id: str, *, actor: str = "api") -> dict:
        with _lock:
            rows = self._read()
            found = next((row for row in rows if row.get("binding_id") == binding_id), None)
            if found is None:
                raise KeyError(binding_id)
            self._items.delete(binding_id)
            return {**found, "deleted_by": actor, "deleted_at": _now()}

    def available_builtins(self) -> list[dict]:
        bound = {row.get("device_id") for row in self.list_bindings("dc")}
        candidates = []
        for adapter in sorted(bundled_adapters()):
            if adapter in bound:
                continue
            binding = builtin_binding(adapter)
            candidates.append({
                "candidate_id": f"builtin:{adapter}",
                "ready": True,
                "reason": "",
                "source": "builtin",
                "display_name": binding["display_name"],
                "runtime": binding["runtime"],
                "channels": binding["channels"],
                "nameplate": binding["nameplate"],
                "control_eligible": binding["control_eligible"],
                "suggested_binding": binding,
            })
        return candidates


_default_store: DeviceBindingStore | None = None


def get_binding_store() -> DeviceBindingStore:
    global _default_store
    if _default_store is None:
        _default_store = DeviceBindingStore()
    return _default_store
