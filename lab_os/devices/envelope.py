"""The electrical and thermal safety envelope enforced at the device layer.

Every DC write goes through ``PowerProxy`` (or, for an approved driver used
directly, ``BoundDriverAdapter``) and is checked here, whoever the caller is:
manual UI, temperature controller, autonomous loop, protocol or agent script.
The limits are the stricter of the global envelope and the device's own
limits (built-in table, then the binding's channel). Turning an output off is
never refused.
"""

from __future__ import annotations

from math import isfinite

from config import get as get_config

DEVICE_LIMITS = {
    "mp711057": {"max_voltage_v": 30.0, "max_current_a": 10.0},
    "spd3303c": {"max_voltage_v": 32.0, "max_current_a": 3.2},
}


class SafetyEnvelopeError(ValueError):
    """A command would leave the safety envelope."""


def global_limits() -> dict:
    """The installation-wide envelope (config ``safety_max_*`` can lower or raise it)."""
    return {
        "max_voltage_v": float(get_config("safety_max_voltage_v", 30.0)),
        "max_current_a": float(get_config("safety_max_current_a", 10.0)),
        "max_power_w": float(get_config("safety_max_power_w", 300.0)),
        "max_temp_c": float(get_config("safety_max_temp_c", 100.0)),
    }


def _binding_limits(device_id: str, channel: str | None) -> dict:
    try:
        from devices.bindings import get_binding_store  # noqa: PLC0415
        binding = get_binding_store().find_by_device_id(device_id) or {}
    except Exception:  # noqa: BLE001 - fall back to the other limits
        return {}
    channels = binding.get("channels") or []
    chosen = next((c for c in channels if channel and c.get("id") == channel), None)
    chosen = chosen or (channels[0] if channels else {})
    return {key: chosen[key] for key in ("max_voltage_v", "max_current_a")
            if chosen.get(key) is not None}


def limits_for(device_id: str, channel: str | None = None) -> dict:
    envelope = global_limits()
    device = dict(DEVICE_LIMITS.get(str(device_id or ""), {}))
    if not device:
        device = _binding_limits(str(device_id or ""), channel)
    for key in ("max_voltage_v", "max_current_a"):
        if device.get(key) is not None:
            envelope[key] = min(envelope[key], float(device[key]))
    return envelope


def _number(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SafetyEnvelopeError(f"{name} must be a number") from exc
    if not isfinite(number) or number < 0:
        raise SafetyEnvelopeError(f"{name} must be a finite, non-negative number")
    return number


def check_dc_write(device_id, channel, voltage, current, is_on) -> None:
    """Refuse an energizing write outside the envelope; an OFF write always passes."""
    if not is_on:
        return
    limits = limits_for(device_id, channel)
    volts = _number(voltage, "voltage")
    amps = _number(current, "current")
    if volts > limits["max_voltage_v"]:
        raise SafetyEnvelopeError(
            f"{volts:g} V exceeds the {limits['max_voltage_v']:g} V limit of {device_id} {channel}")
    if amps > limits["max_current_a"]:
        raise SafetyEnvelopeError(
            f"{amps:g} A exceeds the {limits['max_current_a']:g} A limit of {device_id} {channel}")
    if volts * amps > limits["max_power_w"]:
        raise SafetyEnvelopeError(
            f"{volts:g} V x {amps:g} A = {volts * amps:g} W exceeds the {limits['max_power_w']:g} W limit")


def check_setpoint(device_id, channel, command, value) -> None:
    """Single set_voltage / set_current command on a DC driver."""
    limits = limits_for(device_id, channel)
    key = {"set_voltage": ("max_voltage_v", "V"), "set_current": ("max_current_a", "A")}.get(str(command))
    if key is None:
        return
    number = _number(value, command)
    if number > limits[key[0]]:
        raise SafetyEnvelopeError(f"{number:g} {key[1]} exceeds the {limits[key[0]]:g} {key[1]} limit of {device_id}")


def check_protection(device_id, ovp=None, ocp=None) -> None:
    """OVP/OCP thresholds may not sit above the envelope they protect."""
    limits = limits_for(device_id)
    if ovp is not None and _number(ovp, "ovp") > limits["max_voltage_v"]:
        raise SafetyEnvelopeError(f"OVP {float(ovp):g} V exceeds the {limits['max_voltage_v']:g} V limit")
    if ocp is not None and _number(ocp, "ocp") > limits["max_current_a"]:
        raise SafetyEnvelopeError(f"OCP {float(ocp):g} A exceeds the {limits['max_current_a']:g} A limit")
