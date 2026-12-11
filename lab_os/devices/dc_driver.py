"""DC runtime for an approved profile driver.

The bridge is intentionally narrow: one channel, one voltage setpoint, one
current setpoint, an output command and a mandatory all-off command.  A driver
reaches this bridge only after an armed hardware-in-the-loop validation passed
and approval was recorded, so an approved driver binding is control-eligible
exactly like a built-in runtime.  The binding flag is derived from the current
driver evidence, not frozen at creation time.

Reads use the driver's read-only commands.  Results are cached for a short
interval because the manual DC panel polls status roughly once a second.
"""
from __future__ import annotations

import math
import re
import threading
import time
from typing import Any

from devices.bindings import BindingError, get_binding_store
from devices.driver_adapter import ApprovedDriverAdapter
from instruments.drivers import driver_view, profile_hash
from instruments.profiles import InstrumentProfileStore

_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)")
_WRITE_REQUIRED = ("set_voltage", "set_current")
_READ_REQUIRED = ("read_voltage", "read_current", "read_output")
_POWER_KINDS = {"power_supply", "dc_power_supply", "psu", "power"}

_lock = threading.RLock()
_device_cache: dict[str, "DriverDcDevice"] = {}


class DriverBindingError(ValueError):
    pass


def _is_power_kind(kind: str) -> bool:
    kind = str(kind or "").lower()
    return kind in _POWER_KINDS or "power_supply" in kind or kind.endswith("_psu")


def _commands(proposal: dict) -> dict[str, dict]:
    return {str(item.get("name")): item
            for item in proposal.get("commands") or []
            if item.get("name")}


def _nameplate_text(limits: dict) -> str:
    parts = []
    for key, suffix in (("max_voltage_v", "V"), ("max_current_a", "A"),
                        ("max_power_w", "W")):
        value = limits.get(key)
        if type(value) in (int, float) and math.isfinite(float(value)):
            parts.append(f"{float(value):g}{suffix}")
    return "/".join(parts)


def _profile_and_driver(binding: dict, *, profile=None, driver=None):
    runtime = binding.get("runtime") or {}
    profile_id = (runtime.get("profile_id") or binding.get("profile_id")
                  or runtime.get("proposal_id") or binding.get("proposal_id"))
    if not profile_id:
        raise DriverBindingError("driver binding has no profile_id")
    if profile is None:
        profile = InstrumentProfileStore().get_profile(str(profile_id))
    if profile is None:
        raise DriverBindingError(f"unknown instrument profile '{profile_id}'")
    if driver is None:
        driver = driver_view(profile)
    if driver is None:
        raise DriverBindingError("the profile has no prepared driver")
    if driver.get("profile_id") != profile.get("profile_id"):
        raise DriverBindingError("driver/profile mismatch")
    if binding.get("profile_id") and binding["profile_id"] != profile.get("profile_id"):
        raise DriverBindingError("binding/profile mismatch")
    return profile, driver


def validate_driver_binding(binding: dict, *, profile=None, driver=None) -> dict:
    profile, driver = _profile_and_driver(binding, profile=profile, driver=driver)
    if profile.get("status") != "verified":
        raise DriverBindingError("the instrument profile is not verified")
    if not _is_power_kind(profile.get("kind")):
        raise DriverBindingError("the instrument profile is not a power supply")
    if driver.get("status") != "approved":
        raise DriverBindingError("the driver is not approved")
    hil = driver.get("hil") or {}
    if hil and hil.get("passed") is not True:
        raise DriverBindingError("the driver's hardware validation did not pass")
    if driver.get("execution_allowed") is not True:
        raise DriverBindingError("the driver does not allow execution")
    current_hash = profile_hash(profile)
    if driver.get("profile_hash") != current_hash:
        raise DriverBindingError("the instrument profile changed after driver approval")
    if binding.get("profile_hash") and binding["profile_hash"] != current_hash:
        raise DriverBindingError("the binding profile hash is stale")
    if len(binding.get("channels") or []) != 1:
        raise DriverBindingError("driver DC bindings support exactly one channel")
    channel = binding["channels"][0]
    limits = profile.get("limits") or {}
    for field, limit_key in (("max_voltage_v", "max_voltage_v"),
                             ("max_current_a", "max_current_a"),
                             ("max_power_w", "max_power_w")):
        limit = limits.get(limit_key)
        if limit is None:
            continue
        value = channel.get(field)
        if value is not None and float(value) > float(limit):
            raise DriverBindingError(
                f"channel {field}={value} exceeds profile {limit_key}={limit}"
            )
    commands = _commands(driver)
    writes = {name for name, item in commands.items() if not item.get("read_only")}
    reads = {name for name, item in commands.items() if item.get("read_only")}
    missing_writes = [name for name in _WRITE_REQUIRED if name not in writes]
    if missing_writes:
        raise DriverBindingError(
            "driver is missing DC commands: " + ", ".join(missing_writes)
        )
    for name in ("set_voltage", "set_current"):
        if "{value}" not in str(commands[name].get("request") or ""):
            raise DriverBindingError(f"{name} must use the {{value}} placeholder")
    output_on = commands.get("output_on")
    output_set = commands.get("set_output")
    if output_on is not None and output_on.get("read_only"):
        output_on = None
    if output_set is not None and output_set.get("read_only"):
        output_set = None
    if output_on is None and output_set is None:
        raise DriverBindingError(
            "driver needs an output command: set_output with {value}, or output_on"
        )
    read_aliases = {"read_output": ("read_output", "read_output_state")}
    missing_reads = [
        name for name in _READ_REQUIRED
        if not any(alias in reads for alias in read_aliases.get(name, (name,)))
    ]
    if missing_reads:
        raise DriverBindingError(
            "driver is missing read-only commands: " + ", ".join(missing_reads)
        )
    all_off = (driver.get("safety") or {}).get("all_off_command")
    if not all_off or all_off not in writes:
        raise DriverBindingError("driver has no approved all_off command")
    if "{value}" in str(commands[all_off].get("request") or ""):
        raise DriverBindingError("all_off_command must not require a value")
    if not (driver.get("transport") or {}).get("address_hint"):
        raise DriverBindingError("driver has no transport address")
    return {"profile": profile, "driver": driver, "profile_hash": current_hash}


def _suggested_binding(driver: dict, profile: dict) -> dict:
    limits = profile.get("limits") or {}
    max_v = limits.get("max_voltage_v")
    max_i = limits.get("max_current_a")
    if max_v is None or max_i is None:
        raise DriverBindingError(
            "profile limits need max_voltage_v and max_current_a for a DC binding"
        )
    commands = _commands(driver)
    readback = ["voltage", "current"]
    if "read_power" in commands:
        readback.append("power")
    profile_id = profile["profile_id"]
    channel = {
        "id": "CH1",
        "label": "Output",
        "max_voltage_v": float(max_v),
        "max_current_a": float(max_i),
        "max_power_w": (float(limits["max_power_w"])
                        if limits.get("max_power_w") is not None else None),
        "voltage_step_v": 0.01,
        "current_step_a": 0.001,
        "voltage_precision": 3,
        "current_precision": 3,
        "readback": readback,
    }
    nameplate_limits = {
        "max_voltage_v": channel["max_voltage_v"],
        "max_current_a": channel["max_current_a"],
        "max_power_w": channel["max_power_w"],
    }
    display = f"{profile.get('vendor', '')} {profile.get('model', '')}".strip() \
        or driver.get("title") or profile_id
    return {
        "binding_id": f"dc_{profile_id}".lower(),
        "role": "dc",
        "display_name": display,
        "runtime": {
            "type": "driver",
            "adapter": f"driver:{profile_id}",
            "profile_id": profile_id,
        },
        "device_id": f"driver:{profile_id}",
        "profile_id": profile["profile_id"],
        "profile_hash": profile_hash(profile),
        "template": "dc_v1",
        "channels": [channel],
        "nameplate": {
            "text": _nameplate_text(nameplate_limits) or "—",
            "source": "profile",
            "verified_at": profile.get("verified_at") or "",
            **nameplate_limits,
        },
        "hardware_validation": {
            "status": "validated" if (driver.get("hil") or {}).get("passed") else "legacy",
            "validated_at": (driver.get("hil") or {}).get("run_at") or "",
        },
        "control_eligible": driver_control_eligible(driver),
        "status": "active",
        "source": "approved_driver",
    }


def driver_control_eligible(driver: dict | None) -> bool:
    """An approved driver is as usable as a built-in one once its HIL passed.

    Approval already requires the HIL evidence, so this is the single fact the
    control loops need; a legacy approval without evidence stays ineligible.
    """
    driver = driver or {}
    hil = driver.get("hil") or {}
    return (driver.get("status") == "approved"
            and driver.get("execution_allowed") is True
            and hil.get("passed") is True)


def builtin_port_conflict(driver: dict) -> str:
    """Refuse a driver that targets a port owned by a built-in controller."""
    address = str((driver.get("transport") or {}).get("address_hint") or "").strip().upper()
    if not address:
        return ""
    try:
        builtin = get_binding_store().find_by_device_id("mp711057")
    except Exception:  # noqa: BLE001
        builtin = None
    if builtin and (builtin.get("runtime") or {}).get("type") == "builtin":
        return ("The built-in MP711057 binding already claims this port; "
                "remove it before adding a driver binding.")
    try:
        from core.power_supply import power_ctrl  # noqa: PLC0415
        mp = getattr(power_ctrl, "mp", None)
        mp_port = str(getattr(mp, "port", "") or "").upper()
        monitoring = bool(mp and getattr(mp, "is_monitoring", lambda: False)())
        connected = bool(mp and getattr(mp, "is_connected", lambda: False)())
        if mp_port and address == mp_port and (monitoring or connected):
            return ("The built-in MP711057 driver currently owns this port; "
                    "remove its built-in DC binding or release it first.")
    except Exception:  # noqa: BLE001 - conflict detection must not hide candidates
        pass
    return ""


def driver_transport_addresses() -> set[str]:
    addresses = set()
    try:
        bindings = get_binding_store().list_bindings("dc")
    except Exception:  # noqa: BLE001
        return addresses
    for binding in bindings:
        if (binding.get("runtime") or {}).get("type") != "driver":
            continue
        try:
            validated = validate_driver_binding(binding)
        except Exception:  # noqa: BLE001
            continue
        address = str((validated["driver"].get("transport") or {})
                      .get("address_hint") or "").strip().upper()
        if address:
            addresses.add(address)
    return addresses


def driver_binding_candidate(profile: dict, driver: dict) -> dict:
    base = {
        "candidate_id": f"driver:{profile.get('profile_id')}",
        "source": "approved_profile",
        "display_name": f"{profile.get('vendor', '')} {profile.get('model', '')}".strip(),
        "title": driver.get("title"),
        "profile_id": profile.get("profile_id"),
        "profile_hash": driver.get("profile_hash"),
        "kind": profile.get("kind"),
        "limits": profile.get("limits") or {},
        "hardware_validated": bool((driver.get("hil") or {}).get("passed")),
        "hardware_validated_at": (driver.get("hil") or {}).get("run_at") or "",
    }
    conflict = builtin_port_conflict(driver)
    if conflict:
        return {**base, "ready": False, "reason": conflict}
    try:
        binding = _suggested_binding(driver, profile)
        validate_driver_binding(binding, profile=profile, driver=driver)
    except Exception as exc:  # noqa: BLE001 - expose the blocking evidence
        return {**base, "ready": False, "reason": str(exc)}
    return {
        **base,
        "ready": True,
        "reason": "",
        "channels": binding["channels"],
        "nameplate": binding["nameplate"],
        "control_eligible": driver_control_eligible(driver),
        "runtime": binding["runtime"],
        "suggested_binding": binding,
    }


def _parse_number(values: dict, name: str, default=None):
    item = values.get(name) or {}
    match = _NUMBER_RE.search(str(item.get("response") or ""))
    if not match:
        return default
    try:
        return float(match.group(0))
    except ValueError:
        return default


def _parse_bool(values: dict, name: str, default=None):
    response = str((values.get(name) or {}).get("response") or "").strip().lower()
    if not response:
        return default
    if response in {"1", "on", "true", "enabled"}:
        return True
    if response in {"0", "off", "false", "disabled"}:
        return False
    try:
        return bool(float(_NUMBER_RE.search(response).group(0)))
    except Exception:  # noqa: BLE001
        return default


def _parse_output(values: dict, default=None):
    for name in ("read_output", "read_output_state"):
        if name in values:
            return _parse_bool(values, name, default)
    return default


class DriverDcDevice:
    """DC-shaped facade over an approved profile driver (manual use only)."""

    def __init__(self, binding: dict, driver: dict, profile: dict):
        self.binding = binding
        self.driver = driver
        self.profile = profile
        self.channel_states: dict[str, bool] = {}
        self.adapter = ApprovedDriverAdapter(driver, profile)
        if hasattr(self.adapter, "enable_persistent"):
            self.adapter.enable_persistent()
        self._probe_cache = None
        self._probe_at = 0.0
        self._last_error = None
        self._io_lock = threading.RLock()

    @property
    def channel_id(self) -> str:
        return self.binding["channels"][0]["id"]

    def _probe(self, *, force: bool = False) -> dict:
        with self._io_lock:
            now = time.monotonic()
            if not force and self._probe_cache is not None and now - self._probe_at < 0.8:
                return self._probe_cache
            result = self.adapter.probe()
            self._probe_cache = result
            self._probe_at = now
            self._last_error = result.get("error")
            if result.get("connected"):
                values = result.get("values") or {}
                on = _parse_output(values, None)
                if on is not None:
                    self.channel_states[self.channel_id] = on
            return result

    def connected_cached(self):
        if self._probe_cache is None:
            return False
        return bool(self._probe_cache.get("connected"))

    def is_connected(self) -> bool:
        return bool(self._probe().get("connected"))

    def _values(self) -> dict:
        result = self._probe()
        if not result.get("connected"):
            raise ValueError(result.get("error") or "driver transport is unavailable")
        return result.get("values") or {}

    def read_hardware_params(self, channel: str = "CH1", *, verify_output: bool = False):
        values = self._values()
        voltage = _parse_number(values, "read_voltage")
        current = _parse_number(values, "read_current")
        on = _parse_output(values, None)
        if voltage is None or current is None or on is None:
            raise ValueError("driver read commands did not return voltage/current/output")
        self.channel_states[channel] = on
        return f"{voltage:.3f}", f"{current:.3f}", on

    def read_verified_hardware_params(self, channel: str = "CH1"):
        return self.read_hardware_params(channel, verify_output=True)

    def get_status(self, channel: str = "CH1") -> dict:
        try:
            values = self._values()
        except Exception as exc:  # noqa: BLE001
            return {
                "device": self.binding["device_id"], "channel": channel,
                "voltage": "0.00", "current": "0.00", "power": None,
                "voltage_set": "", "current_set": "",
                "is_on": False, "is_connected": False, "error": str(exc),
            }
        voltage = _parse_number(values, "read_voltage")
        current = _parse_number(values, "read_current")
        power = _parse_number(values, "read_power")
        on = _parse_output(values, self.channel_states.get(channel, False))
        self.channel_states[channel] = bool(on)
        return {
            "device": self.binding["device_id"], "channel": channel,
            "voltage": f"{voltage:.3f}" if voltage is not None else "0.00",
            "current": f"{current:.3f}" if current is not None else "0.00",
            "power": f"{power:.3f}" if power is not None else None,
            "voltage_set": "", "current_set": "",
            "is_on": bool(on), "is_connected": True,
        }

    def _apply(self, name: str, value=None):
        if value is None:
            return self.adapter.apply(name, confirm=True)
        return self.adapter.apply(name, value=value, confirm=True)

    def _all_off(self):
        result = self.adapter.stop()
        if result.get("status") == "error":
            # SCPI write commands often have no reply. If the stop command was
            # sent but its acknowledgment did not match, trust a fresh output
            # readback that says OFF rather than reporting a false failure.
            probe = self._probe(force=True)
            values = probe.get("values") or {}
            on = _parse_output(values, None) if probe.get("connected") else None
            if probe.get("connected") and on is False:
                self.channel_states[self.channel_id] = False
                return {
                    "status": "stopped",
                    "device_id": self.binding["device_id"],
                    "verified_by_readback": True,
                    "response_warning": result.get("error") or "",
                }
            raise ValueError(result.get("error") or "all_off command failed")
        return result

    def apply_command(self, name: str, value=None):
        """Apply one approved command through this device's own transport.

        The DC layer keeps this device's serial connection; the device registry
        delegates writes here rather than opening a second handle to the port.
        """
        with self._io_lock:
            return self._apply(name, value)

    def control_eligible(self) -> bool:
        return driver_control_eligible(self.driver)

    def stop_all(self) -> dict:
        with self._io_lock:
            return self._all_off()

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        if channel != self.channel_id:
            raise ValueError(f"driver output is {self.channel_id}, not {channel}")
        conf = self.binding["channels"][0]
        voltage = float(voltage)
        current = float(current)
        if not (0 <= voltage <= float(conf["max_voltage_v"])):
            raise ValueError("voltage is outside the bound channel limit")
        if not (0 <= current <= float(conf["max_current_a"])):
            raise ValueError("current is outside the bound channel limit")
        with self._io_lock:
            if not is_on:
                result = self._all_off()
                self.channel_states[channel] = False
                return result
            commands = _commands(self.driver)
            try:
                self._apply("set_voltage", voltage)
                self._apply("set_current", current)
                output = commands.get("set_output")
                if output is not None and not output.get("read_only"):
                    request = str(output.get("request") or "")
                    self._apply("set_output", 1 if "{value}" in request else None)
                elif commands.get("output_on") and not commands["output_on"].get("read_only"):
                    self._apply("output_on")
                else:
                    raise ValueError("approved driver has no output-on command")
                time.sleep(0.2)
                probe = self._probe(force=True)
                on = _parse_output(probe.get("values") or {}, None)                     if probe.get("connected") else None
                if on is False:
                    raise ValueError("output did not turn on after the approved command")
            except Exception:
                try:
                    self._all_off()
                finally:
                    self.channel_states[channel] = False
                raise
            self.channel_states[channel] = True
            return {"status": "success", "device_id": self.binding["device_id"],
                    "channel": channel, "voltage": voltage, "current": current}

    def cut_output(self, channel: str = "CH1") -> bool:
        with self._io_lock:
            self._all_off()
            self.channel_states[channel] = False
            return True

    def set_protection(self, ovp=None, ocp=None):
        raise ValueError("the approved driver has no protection command")

    def close(self):
        with self._io_lock:
            close = getattr(self.adapter, "close_connection", None)
            if callable(close):
                close()
            self._probe_cache = None
            self._probe_at = 0.0

    def read_info(self) -> dict:
        return {
            "idn": f"{self.profile.get('vendor', '')} {self.profile.get('model', '')}".strip(),
            "profile_id": self.profile.get("profile_id"),
            "error": self._last_error or "",
        }


def device_for_binding(binding: dict) -> DriverDcDevice:
    if (binding.get("runtime") or {}).get("type") != "driver":
        raise DriverBindingError("binding is not a driver runtime")
    validated = validate_driver_binding(binding)
    key = binding["binding_id"]
    with _lock:
        cached = _device_cache.get(key)
        if cached and cached.driver.get("status") == "approved" \
                and cached.binding.get("profile_hash") == binding.get("profile_hash"):
            return cached
        if cached is not None:
            # The old device may still hold the serial port open (persistent
            # transport); close it before the replacement can open the port.
            try:
                cached.close()
            except Exception:  # noqa: BLE001 - best-effort release
                pass
        device = DriverDcDevice(binding, validated["driver"], validated["profile"])
        _device_cache[key] = device
        return device


def device_for_device_id(device_id: str) -> DriverDcDevice | None:
    binding = get_binding_store().find_by_device_id(device_id)
    if not binding or (binding.get("runtime") or {}).get("type") != "driver":
        return None
    return device_for_binding(binding)


def binding_control_eligible(binding: dict) -> bool:
    """Current control eligibility, from the stored profile/driver evidence."""
    try:
        validated = validate_driver_binding(binding)
    except Exception:  # noqa: BLE001 - an invalid binding is simply ineligible
        return False
    return driver_control_eligible(validated["driver"])


def binding_status(binding: dict) -> dict:
    """Cheap cached status for device listings; does not open the transport."""
    key = binding.get("binding_id")
    with _lock:
        device = _device_cache.get(key)
    control_eligible = binding_control_eligible(binding)
    if device is None:
        return {
            "connected": False, "is_on": False, "runtime": "driver",
            "probed": False, "control_eligible": control_eligible,
        }
    on = bool(device.channel_states.get(device.channel_id, False))
    return {
        "connected": device.connected_cached(),
        "is_on": on,
        "runtime": "driver",
        "probed": device._probe_cache is not None,
        "execution_allowed": True,
        "control_eligible": control_eligible,
    }


def close_device_for_device_id(device_id: str):
    binding = get_binding_store().find_by_device_id(device_id)
    if not binding:
        return
    with _lock:
        device = _device_cache.pop(binding.get("binding_id"), None)
    if device is not None:
        device.close()


def clear_device_cache():
    with _lock:
        devices = list(_device_cache.values())
        _device_cache.clear()
    for device in devices:
        device.close()
