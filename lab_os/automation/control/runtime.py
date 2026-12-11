"""Shared temperature-control runtime: constants, live state and device I/O.

Every control module (target, spec, calibration, preflight, reporting,
profiles, lifecycle) reads and writes the live state through this module's
attributes (``rt._state``, ``rt._lock`` ...), so there is exactly one copy of
it and no control module imports ``automation.controller``. Tests patch the
device seams (``power_ctrl``, ``lab_os_client``, ``_read_power`` ...) here.
"""

import math
import os
import threading
import time

import numpy as np

from core.events import broadcast_event
from automation.lab_os_client import LabOsApiError, client as lab_os_client
from automation.control_law import (
    HOLD_STABLE_BAND_C, POWER_TRIP_TOLERANCE_FRAC, POWER_TRIP_TOLERANCE_W,
    _amp_rate_limit, _apply_overshoot_guard, _clamp, _control_temperature,
    _feedforward_current, _filtered_temperature, _hold_stability,
    _limit_power_slew, _max_temp_jump, _power_over_limit, _recent_trend,
    _resistance_estimate, _update_integral,
)
from config import get
from core.power_supply import power_ctrl
from devices import envelope
from core.video import get_video_manager

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "collected_data", "temp_control")

# Fixed control-law tick. It is deliberately not agent-tunable: the chart's
# sample interval is the separate, per-run `sample_sec` owned by the monitor.
CONTROL_INTERVAL_SEC = 2.0

# Timing bounds only. The electrical and temperature caps come from the device
# envelope (config ``safety_max_*``), the same ones the thermal guard and the
# device layer enforce.
SAFETY = {
    "sample_interval_sec": CONTROL_INTERVAL_SEC,
    "calibration_max_sec": 300.0,
    "max_ramp_sec": 7200.0,
    "max_hold_sec": 3600.0,
}

POWER_TRIP_CONSECUTIVE = 2

# Hold stability is separate from strict target reaching. The final target can
# be "reached" while the hold oscillates or overshoots; require every accepted
# hold sample to stay within this band around the target.

# The electrical envelope lives at the device layer and applies to every
# caller; the controller reads the same limits.
DEVICE_LIMITS = envelope.DEVICE_LIMITS


def device_safety_limits():
    """The active supply's limits within the installation envelope.

    One source for every cap: a target above the configured
    ``safety_max_temp_c`` is refused up front instead of being cut mid-run by
    the thermal guard.
    """
    active = getattr(power_ctrl, "active", "spd3303c") or "spd3303c"
    limits = envelope.limits_for(active)
    return {key: limits[key] for key in ("max_temp_c", "max_voltage_v", "max_current_a", "max_power_w")}


def _model_consistent(c_thermal, k_loss, reference=None):
    """Reject a live fit that jumps to a different specimen.

    A fit can have a high R² yet imply a completely different C/k (one
    fit produced C=22.35 J/K against a known C≈10.8 J/K).
    Do not hard-stop on such a model and do not warm-start it.

    These bands are deliberately loose: this helper is also used when deciding
    whether a saved profile describes the same specimen. Feedforward acceptance
    uses the tighter ``_feedforward_live_consistent`` below.
    """
    try:
        c = float(c_thermal)
        k = float(k_loss)
    except (TypeError, ValueError):
        return False
    if not (1.0 <= c <= 1e7 and 1e-5 <= k <= 100.0):
        return False
    if not reference:
        return True
    try:
        c0 = float(reference.get("c_thermal_j_per_k"))
        k0 = float(reference.get("k_loss_w_per_k"))
    except (TypeError, ValueError):
        return True
    if not c0 or not k0:
        return True
    if not (0.5 <= c / c0 <= 1.5):
        return False
    if not (0.5 <= k / k0 <= 2.0):
        return False
    return True


def _feedforward_live_consistent(c_thermal, k_loss, reference=None, r2=None):
    """Accept a live fit for feedforward only when it is close to the warm model.

    The live fit is a feedforward aid, not a safety sensor. A short-window fit
    can be statistically acceptable yet move C/k far enough to cut power and
    miss the target (one run: warm C=10.8/k=0.295, live C=8.6/k=0.175,
    R²=0.94; peak power stayed at 66% of cap and the run ended 5 °C short).
    When a warm profile exists it is the stronger prior. A live fit more than
    10% away in C or 15% away in k is rejected and the warm model stays in use;
    another fit (C=9.24, k=0.218 vs warm 10.83/0.295, R²=0.96) was
    within the old 0.85/0.70 bounds but still caused a real 7 °C hold dip.
    """
    try:
        if r2 is not None and float(r2) < 0.90:
            return False
    except (TypeError, ValueError):
        return False
    if not reference:
        return True
    try:
        c = float(c_thermal)
        k = float(k_loss)
        c0 = float(reference.get("c_thermal_j_per_k"))
        k0 = float(reference.get("k_loss_w_per_k"))
    except (TypeError, ValueError):
        return True
    if not c0 or not k0:
        return True
    if not (0.90 <= c / c0 <= 1.10):
        return False
    if not (0.85 <= k / k0 <= 1.15):
        return False
    return True


# Control strategies are selected by the agent and executed here. They only
# change how aggressively the deterministic loop follows the same setpoint and
# safety envelope; they never add a stop condition.
STRATEGY_TUNING = {
    "smooth": {
        "temp_filter_samples": 3,
        "max_power_slew_w_per_s": 1.5,
        "kp_a_per_c": 0.020,
        "ki_a_per_c_s": 0.0015,
        "deadband_c": 0.5,
        "integral_limit_a": 0.12,
        "feedforward_scale": 0.95,
        "catchup_slope_factor": 1.2,
        "no_model_step_a": 0.10,
        "overshoot_bleed_a_per_c": 0.12,
    },
    "balanced": {
        "temp_filter_samples": 3,
        "max_power_slew_w_per_s": 3.0,
        "kp_a_per_c": 0.035,
        "ki_a_per_c_s": 0.0030,
        "deadband_c": 0.4,
        "integral_limit_a": 0.25,
        "feedforward_scale": 0.98,
        "catchup_slope_factor": 1.5,
        "no_model_step_a": 0.16,
        "overshoot_bleed_a_per_c": 0.15,
    },
    "fast": {
        "temp_filter_samples": 1,
        "max_power_slew_w_per_s": 8.0,
        "kp_a_per_c": 0.050,
        "ki_a_per_c_s": 0.0060,
        "deadband_c": 0.2,
        "integral_limit_a": 0.40,
        "feedforward_scale": 1.0,
        "catchup_slope_factor": 2.0,
        "no_model_step_a": 0.25,
        "overshoot_bleed_a_per_c": 0.20,
    },
}
DEFAULT_STRATEGY = "smooth"


def _resolve_control_tuning(strategy=None, temp_filter_samples=None,
                            max_power_slew_w_per_s=None):
    """Resolve an agent-selected strategy into deterministic loop gains.

    Unknown strategies fail loudly instead of silently falling back, so an
    agent typo cannot change the controller without the operator noticing.
    """
    name = str(strategy or DEFAULT_STRATEGY).strip().lower()
    if name not in STRATEGY_TUNING:
        raise ValueError(f"strategy must be one of {list(STRATEGY_TUNING)}")
    tuning = {"strategy": name, **STRATEGY_TUNING[name]}
    if temp_filter_samples is not None:
        try:
            samples = int(temp_filter_samples)
        except (TypeError, ValueError):
            raise ValueError("temp_filter_samples must be an integer")
        tuning["temp_filter_samples"] = int(_clamp(samples, 1, 9))
    if max_power_slew_w_per_s is not None:
        try:
            slew = float(max_power_slew_w_per_s)
        except (TypeError, ValueError):
            raise ValueError("max_power_slew_w_per_s must be a number")
        if not math.isfinite(slew):
            raise ValueError("max_power_slew_w_per_s must be finite")
        tuning["max_power_slew_w_per_s"] = _clamp(slew, 0.1, 50.0)
    return tuning


def _plan_estimate_for_profile(profile, target_c, ramp_sec, max_power_w,
                               ambient_c, max_temp_c):
    """Deterministic plan estimate for one active profile.

    This is a planning/advisory calculation only. It never sets a current or
    voltage; the controller still uses its closed-loop feedforward/PI.
    """
    name = profile.get("name")
    try:
        c = float(profile.get("c_thermal_j_per_k"))
        k = float(profile.get("k_loss_w_per_k"))
        target = float(target_c)
        ramp = max(1.0, float(ramp_sec or 1.0))
        max_power = max(0.0, float(max_power_w or 0.0))
        ambient = float(
            ambient_c if ambient_c is not None
            else profile.get("ambient_c") or 0.0
        )
        max_temp = float(
            max_temp_c if max_temp_c is not None
            else device_safety_limits()["max_temp_c"]
        )
    except (TypeError, ValueError):
        raise ValueError("Invalid plan estimate inputs")
    if c <= 0 or k <= 0:
        raise ValueError(f"Profile '{name}' has invalid C/k")
    delta = max(0.0, target - ambient)
    hold_power = k * delta
    slope = (target - ambient) / ramp
    peak_power = hold_power + c * slope
    max_steady = ambient + (max_power / k if k else 0.0)
    margin = max_temp - target
    feasible = bool(max_power >= hold_power and max_steady >= target)
    warnings = []
    if not feasible:
        if max_power < hold_power:
            warnings.append(
                f"max_power {max_power:.1f} W is below the estimated steady hold "
                f"power {hold_power:.1f} W for {target:.1f} °C"
            )
        if max_steady < target:
            warnings.append(
                f"max steady temperature at {max_power:.1f} W is {max_steady:.1f} °C, "
                f"below target {target:.1f} °C"
            )
    if max_power < peak_power:
        warnings.append(
            f"max_power {max_power:.1f} W is below the estimated ramp peak "
            f"{peak_power:.1f} W; the target may be reached late"
        )
    if margin < 15.0:
        warnings.append(
            f"target is only {margin:.1f} °C below max_temp {max_temp:.1f} °C; "
            "use smooth control and expect limited overshoot margin"
        )
    return {
        "profile_name": name,
        "r_cold_ohm": profile.get("r_cold_ohm"),
        "trusted": bool(profile.get("trusted")),
        "fit_r2": profile.get("fit_r2"),
        "c_thermal_j_per_k": c,
        "k_loss_w_per_k": k,
        "ambient_c": round(ambient, 2),
        "target_c": round(target, 2),
        "ramp_sec": round(ramp, 2),
        "max_power_w": round(max_power, 2),
        "hold_power_w": round(hold_power, 2),
        "estimated_peak_power_w": round(peak_power, 2),
        "estimated_final_c": round(target if feasible else max_steady, 2),
        "max_steady_c_at_max_power": round(max_steady, 2),
        "margin_to_max_c": round(margin, 2),
        "feasible": feasible,
        "warnings": warnings,
    }


_state = {
    "running": False,
    "phase": "idle",
    "run_id": None,
    "cam_id": None,
    "channel": "CH1",
    "target_c": None,
    "ramp_sec": None,
    "hold_sec": None,
    "elapsed": 0.0,
    "temp_set": None,
    "temp": None,
    "error": None,
    "voltage": None,
    "current": None,
    "power": None,
    "i_cmd": None,
    "mode": None,
    "profile_name": None,
    "probe_r": None,
    "known_profile": None,
    "profile_selection_source": None,
    "recording": False,
    "monitor_plan": None,
    "message": None,
    "started_at": None,
    "finished_at": None,
    "last_update": None,
}

_stop_event = threading.Event()
_thread = None
_lock = threading.RLock()
_last_result = {}
_last_vlm_error = {"message": None}
_live_reading = (None, 0.0)
_supervision_samples = []
_agent_decisions = []


def _read_power(channel):
    v_str, i_str, on = power_ctrl.read_hardware_params(channel)
    v = float(v_str) if v_str not in (None, "") else 0.0
    i = float(i_str) if i_str not in (None, "") else 0.0
    return v, i, bool(on)


def _check_start_cancelled():
    if _stop_event.is_set():
        raise RuntimeError("Temperature control startup was cancelled")


def _energize(channel, voltage, current):
    """Prevent an ON command after an explicit stop has been accepted."""
    with _lock:
        if _stop_event.is_set():
            return False
        if _state.get("running") and _state.get("deadline") and time.time() >= _state["deadline"]:
            raise RuntimeError("Approved experiment time expired")
        power_ctrl.write_channel_params(channel, voltage, current, True)
        return True


def _require_control_eligible():
    check = getattr(power_ctrl, "control_eligible", None)
    if callable(check) and not check():
        raise ValueError(
            "The active DC device is manual-only; select a control-eligible "
            "supply before starting a controlled run."
        )


def _read_temp(video_manager, cam_id, samples=3, width=960, track_freeze=True):
    """Ask the Lab OS VLM API for a fresh reading.

    The OCR internals (frame grab, rotation, freeze/black checks, provider
    config) live in Lab OS. This client only consumes the API; the control loop
    keeps its own jump/flat/shadow safety checks.
    """
    global _last_vlm_error
    try:
        result = lab_os_client.read_vlm(
            cam_id, width=width, samples=samples, track_freeze=track_freeze
        )
    except LabOsApiError as exc:
        _last_vlm_error = {"message": str(exc)}
        print(f"[TempControl] VLM API read failed: {exc}")
        return None
    except Exception as exc:
        _last_vlm_error = {"message": f"{type(exc).__name__}: {exc}"}
        print(f"[TempControl] VLM API read failed: {exc}")
        return None

    _last_vlm_error = {"message": result.get("error")}
    if not result.get("valid") or result.get("temp_c") is None:
        print(f"[TempControl] no valid temp from VLM API: {result.get('error')}")
        return None
    return float(result["temp_c"])


def _infer_mode(v_set, i_set, v_meas, i_meas):
    if i_meas < 0.02:
        return "OFF"
    if v_meas >= v_set * 0.95 and i_meas < i_set * 0.9:
        return "CV"
    return "CC"




def _fit_thermal_model(samples, ambient):
    """Fit C (J/K) and k (W/K) from dT/dt = (P - k*(T-Tamb)) / C.

    OCR readings carry ~0.5-3 °C of noise at ~3 s spacing, so a point-to-point
    derivative is pure noise. The series is median-filtered and dT/dt is
    estimated by least squares over a short sliding window instead.

    Returns (C, k, r2) or (None, None, None).
    """
    rows = [
        (float(s["elapsed"]), float(s["temp"]), float(s.get("power") or 0.0))
        for s in samples
        if s.get("temp") is not None and s.get("valid", True)
    ]
    if len(rows) < 10:
        return None, None, None

    ts = np.array([r[0] for r in rows], dtype=float)
    temps = np.array([r[1] for r in rows], dtype=float)
    powers = np.array([r[2] for r in rows], dtype=float)

    smooth = temps.copy()
    for i in range(1, len(temps) - 1):
        smooth[i] = float(np.median(temps[i - 1:i + 2]))

    win = 5
    data = []
    for i in range(win - 1, len(rows)):
        t = ts[i - win + 1:i + 1]
        y = smooth[i - win + 1:i + 1]
        if t[-1] - t[0] < 2.0:
            continue
        p = float(powers[i - win + 1:i + 1].mean())
        if p <= 0.5:
            continue
        slope = float(np.polyfit(t - t[0], y, 1)[0])
        data.append((p, float(y.mean()) - ambient, slope))
    if len(data) < 6:
        return None, None, None

    x1 = np.array([r[0] for r in data], dtype=float)
    x2 = np.array([r[1] for r in data], dtype=float)
    y = np.array([r[2] for r in data], dtype=float)
    A = np.column_stack([x1, x2])
    try:
        coef, _, _, _ = np.linalg.lstsq(A, y, rcond=None)
    except Exception:
        return None, None, None
    a, b = float(coef[0]), float(coef[1])
    if a <= 1e-9:
        return None, None, None
    c_thermal = 1.0 / a
    k_loss = -b / a
    if k_loss <= 0 or c_thermal <= 0:
        return None, None, None
    pred = A @ coef
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0

    # The slope-based R2 above is dominated by OCR noise. Report the fit in
    # temperature space instead, where the identified model is integrated over
    # the measured power: that is the error the controller actually cares about.
    if c_thermal > 0 and k_loss > 0:
        preds = np.empty(len(ts), dtype=float)
        preds[0] = temps[0]
        for i in range(1, len(ts)):
            dt = ts[i] - ts[i - 1]
            if dt <= 0:
                dt = 0.0
            preds[i] = preds[i - 1] + dt * (powers[i - 1] - k_loss * (preds[i - 1] - ambient)) / c_thermal
        ss_res = float(((temps - preds) ** 2).sum())
        ss_tot = float(((temps - temps.mean()) ** 2).sum())
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return c_thermal, k_loss, r2


def _estimate_live_model(samples, ambient):
    """Estimate (C, k, r2) from the run so far, or None while the data is still
    too short/shallow to separate heat capacity from heat loss.

    The specimen is identified online: a couple of tens of seconds into a normal
    ramp the temperature rise is large enough to split C from k, so no separate
    calibration step is needed.
    """
    if not samples:
        return None
    temps = [float(s["temp"]) for s in samples
             if s.get("temp") is not None and s.get("valid", True)]
    if len(temps) < 12:
        return None
    if max(temps) - min(temps) < 6.0:
        return None
    fit = _fit_thermal_model(samples, ambient)
    # _fit_thermal_model returns (None, None, None) when the data cannot
    # separate C from k. A non-empty tuple is truthy, so the callers used to
    # install a model with None coefficients and crash on the next power step
    # ("unsupported operand type(s) for *: 'NoneType' and 'float'").
    if not fit or fit[0] is None or fit[1] is None:
        return None
    return fit


def _probe_resistance(channel, max_voltage, max_current):
    """2 s low-power probe returning the load resistance in ohms (or None).

    The cold resistance is the fastest way to tell which specimen is connected
    without the user naming it.
    """
    try:
        v_probe = min(5.0, max_voltage)
        i_probe = min(0.5, max_current)
        if not _energize(channel, v_probe, i_probe) or _stop_event.wait(2.0):
            return None
        pv, pi, _ = _read_power(channel)
        if pi > 0.02:
            return pv / pi
    except Exception as e:
        print(f"[TempControl] resistance probe failed: {e}")
    finally:
        try:
            power_ctrl.write_channel_params(channel, 0, 0, False)
        except Exception:
            pass
    return None


def read_output_state(channel):
    """Verify output after the worker's cutoff, while it still owns the PSU."""
    try:
        if not power_ctrl.is_connected():
            raise RuntimeError("supply disconnected")
        measured_voltage, measured_current, on = power_ctrl.read_verified_hardware_params(channel)
        voltage, current = float(measured_voltage), float(measured_current)
        if not (math.isfinite(voltage) and math.isfinite(current)):
            raise ValueError("invalid electrical readback")
        return {"state": "on" if on or abs(voltage) > 0.1 or abs(current) > 0.01 else "off",
                "voltage_v": voltage, "current_a": current}
    except Exception:
        return {"state": "unknown", "voltage_v": None, "current_a": None}


def verify_output_off(channel, attempts=4, delay=0.3):
    """Read the output state, allowing the supply time to drop after OUTP OFF.

    The MP711057 takes a moment to de-energise and its OUTP?/measure readback
    occasionally times out. Retrying avoids aborting a whole run because of a
    single stale read, while still refusing to proceed if the output really
    stays on.
    """
    state = read_output_state(channel)
    for _ in range(max(0, attempts - 1)):
        if state["state"] == "off":
            break
        time.sleep(delay)
        state = read_output_state(channel)
    return state
