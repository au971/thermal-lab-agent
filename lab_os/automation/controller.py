"""Closed-loop temperature control for the MP711057 / SPD3303C power supply.

Reads temperature from one camera (VLM OCR), follows a linear ramp trajectory,
and adjusts the power-supply current setpoint. The LLM agent supervises this
service; it never runs inside the control loop.

This module is the public entry point. The implementation lives in
``automation.control``: ``runtime`` (constants, live state, device I/O),
``lifecycle`` (owned runs), ``target``/``spec``/``calibration`` (executors),
``preflight``, ``profiles`` and ``reporting``. Nothing there imports this
module. Live state and device seams are deliberately *not* re-exported here:
read or patch them on ``automation.control.runtime``.
"""

import datetime

from automation.control import calibration as cal
from automation.control import lifecycle as lc
from automation.control import preflight as pf
from automation.control import profiles as pr
from automation.control import reporting as rp
from automation.control import runtime as rt
from automation.control import spec as sp
from automation.control import target as tg

# Public API and pure helpers (functions/constants only; no mutable state).
from automation.control.runtime import (  # noqa: F401
    CONTROL_INTERVAL_SEC, DEFAULT_STRATEGY, DEVICE_LIMITS, POWER_TRIP_CONSECUTIVE,
    SAFETY, STRATEGY_TUNING, _amp_rate_limit, _apply_overshoot_guard, _clamp,
    _control_temperature, _estimate_live_model, _feedforward_current,
    _feedforward_live_consistent, _filtered_temperature, _hold_stability,
    _infer_mode, _limit_power_slew, _model_consistent, _plan_estimate_for_profile,
    _recent_trend, _resolve_control_tuning, _update_integral,
    device_safety_limits, read_output_state, verify_output_off,
)
from automation.control.profiles import (  # noqa: F401
    AGENT_CONTROL_MODE, PROFILE_ACTIONS, RUN_ID_RE, _active_matching_profiles,
    _candidate_consistency, _candidate_fit_valid, _candidate_from_summary,
    _choose_warm_profile, _load_profiles, _profile_has_fit, _profile_r_matches,
    _profile_rank, _read_run_summary, _update_run_history_for_profile,
    _write_run_summary, delete_profile, get_profiles, get_run_history,
    promote_profile, prune_invalid_profiles,
)
from automation.control.calibration import _run_calibration, _start_calibration  # noqa: F401
from automation.control.target import SPEC_STEP_TYPES, _run  # noqa: F401
from automation.control.spec import _normalize_spec, _run_spec, _start_spec, start_spec  # noqa: F401
from automation.control.reporting import (  # noqa: F401
    _public_result, _record_supervision, _reset_supervision, _show_temperature,
    finalize_temperature_run, get_history, get_last_result, get_last_vlm_error,
    get_live_temperatures, get_status, get_supervision,
    record_agent_decision,
)


def estimate_temperature_plan(target_c, ramp_sec=100.0, hold_sec=0.0,
                               max_power_w=24.0, max_temp_c=None,
                               ambient_c=None, profile_name=None):
    """Estimate a plan for the agent; never writes a control setpoint."""
    profiles = pr._load_profiles()
    if profile_name:
        profile = profiles.get(str(profile_name))
        if profile is None or not pr._profile_has_fit(profile):
            raise ValueError(f"Unknown or invalid active profile: {profile_name}")
        selected = [profile]
    else:
        selected = [
            profile for profile in profiles.values() if pr._profile_has_fit(profile)
        ]
    if not selected:
        raise ValueError("No active thermal profiles are available")
    estimates = [
        rt._plan_estimate_for_profile(
            profile, target_c, ramp_sec, max_power_w, ambient_c, max_temp_c
        )
        for profile in selected
    ]
    return {
        "target_c": float(target_c),
        "ramp_sec": float(ramp_sec),
        "hold_sec": float(hold_sec or 0.0),
        "max_power_w": float(max_power_w),
        "ambient_c": ambient_c,
        "profiles": estimates,
        "feasible_profiles": [
            estimate["profile_name"] for estimate in estimates if estimate["feasible"]
        ],
    }


# --------------------------------------------------------------------------
# control loop
# --------------------------------------------------------------------------

def start_control(cfg):
    rt._require_control_eligible()
    return lc._start_owned_run(_start_control, cfg)


def _start_control(cfg, owner):
    request_started_at = datetime.datetime.now().isoformat(timespec="seconds")
    cam_id = str(cfg.get("cam_id") or "").strip()

    mode = str(cfg.get("mode") or "target").strip().lower()
    if mode in ("calibration", "calibrate", "calib"):
        return cal._start_calibration(cfg, cam_id, owner)

    if cfg.get("target_c") is None:
        raise ValueError("target_c is required unless mode='calibration'")
    if cfg.get("max_power_w") is None:
        raise ValueError("max_power_w is required; choose a power budget for this run")

    limits = rt.device_safety_limits()
    target = float(cfg.get("target_c"))
    ramp_sec = float(cfg.get("ramp_sec", 300))
    hold_sec = float(cfg.get("hold_sec", 0))
    if not (0 < target <= limits["max_temp_c"]):
        raise ValueError(f"target_c must be in (0, {limits['max_temp_c']:.0f}]")
    ramp_sec = rt._clamp(ramp_sec, 10.0, rt.SAFETY["max_ramp_sec"])
    hold_sec = rt._clamp(hold_sec, 0.0, rt.SAFETY["max_hold_sec"])

    max_temp = rt._clamp(float(cfg.get("max_temp_c") or limits["max_temp_c"]), 0.0, limits["max_temp_c"])
    max_current = rt._clamp(float(cfg.get("max_current_a") or limits["max_current_a"]), 0.0, limits["max_current_a"])
    max_voltage = rt._clamp(float(cfg.get("max_voltage_v") or limits["max_voltage_v"]), 0.0, limits["max_voltage_v"])
    max_power = rt._clamp(float(cfg["max_power_w"]), 1.0, limits["max_power_w"])
    interval = rt.CONTROL_INTERVAL_SEC
    cool_sec = rt._clamp(float(cfg.get("cool_sec") or 0.0), 0.0, rt.SAFETY["max_hold_sec"])
    sample_sec = rt._clamp(float(cfg.get("sample_sec") or 10.0), 2.0, 120.0)
    tuning = rt._resolve_control_tuning()

    if target >= max_temp - 1.0:
        raise ValueError("target_c must be at least 1 °C below max_temp_c")

    norm = {
        "cam_id": cam_id,
        "channel": str(cfg.get("channel") or "CH1"),
        "target_c": target,
        "ramp_sec": ramp_sec,
        "hold_sec": hold_sec,
        "max_temp_c": max_temp,
        "max_current_a": max_current,
        "max_voltage_v": max_voltage,
        "max_power_w": max_power,
        "sample_interval_sec": interval,
        "cool_sec": cool_sec,
        "sample_sec": sample_sec,
        "plan_id": cfg.get("plan_id") or None,
        "profile_name": cfg.get("profile_name") or None,
        "environment_note": str(cfg.get("environment_note") or "").strip() or None,
        "request_started_at": request_started_at,
        "strategy": tuning["strategy"],
        "control_tuning": tuning,
    }

    # Synchronous preflight: camera frame + valid initial temperature. This
    # makes /start return a real error instead of a misleading "started".
    ambient = pf._preflight(norm)
    norm["ambient"] = ambient

    # ---- identify the specimen ----
    # A 2 s low-power probe gives the cold resistance, the quickest way to tell
    # which specimen is connected without the user naming it.
    probe_r = rt._probe_resistance(norm["channel"], max_voltage, max_current)
    norm["probe_r"] = probe_r

    profiles = pr._load_profiles()
    requested_profile = norm["profile_name"]
    if requested_profile:
        if requested_profile not in profiles:
            raise ValueError(f"Unknown active profile: {requested_profile}")
        warm = pr._choose_warm_profile(profiles, requested_profile, probe_r)
        if warm is None:
            raise ValueError(
                f"Profile '{requested_profile}' is invalid or does not match the current "
                f"cold resistance ({probe_r}); choose another active profile"
            )
        profile_selection_source = "agent"
    else:
        candidates = pr._active_matching_profiles(profiles, probe_r)
        if len(candidates) > 1:
            names = ", ".join(sorted(profile["name"] for profile in candidates))
            raise ValueError(
                "Multiple active profiles match this cold resistance; "
                f"select profile_name explicitly: {names}"
            )
        warm = candidates[0] if candidates else None
        profile_selection_source = "auto" if warm else None
    norm["profile_selection_source"] = profile_selection_source
    norm["warm_model"] = (
        {
            "name": warm["name"],
            "c_thermal_j_per_k": warm["c_thermal_j_per_k"],
            "k_loss_w_per_k": warm["k_loss_w_per_k"],
            "fit_r2": warm.get("fit_r2"),
            "ambient_c": warm.get("ambient_c"),
        }
        if warm else None
    )
    norm["known_profile"] = warm["name"] if warm else None
    plan_estimate = None
    if warm:
        plan_estimate = rt._plan_estimate_for_profile(
            warm, target, ramp_sec, max_power, ambient, max_temp
        )
        if not plan_estimate["feasible"]:
            detail = "; ".join(plan_estimate.get("warnings") or [])
            raise ValueError(f"Plan is physically infeasible: {detail}")
    norm["plan_estimate"] = plan_estimate
    if warm:
        print(f"[TempControl] recognized specimen '{warm['name']}' (R={probe_r:.2f} ohm, "
              f"source={profile_selection_source})")
    elif probe_r:
        print(f"[TempControl] new specimen, R={probe_r:.2f} ohm; will learn during the ramp")

    with rt._lock:
        rt._state.update({
            "running": True,
            "phase": "starting",
            "run_id": None,
            "cam_id": cam_id,
            "channel": norm["channel"],
            "target_c": target,
            "ramp_sec": ramp_sec,
            "hold_sec": hold_sec,
            "elapsed": 0.0,
            "temp_set": None,
            "temp": round(ambient, 2),
            "error": None,
            "voltage": None,
            "current": None,
            "power": None,
            "i_cmd": None,
            "mode": None,
            "profile_name": norm["profile_name"],
            "probe_r": round(probe_r, 3) if probe_r else None,
            "known_profile": norm["known_profile"],
            "profile_selection_source": profile_selection_source,
            "plan_estimate": plan_estimate,
            "strategy": tuning["strategy"],
            "control_tuning": tuning,
            "recording": True,
            "monitor_plan": None,
            "message": f"starting from {ambient:.1f} °C",
            "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
        })
    print(
        f"[Temperature control] started: {cam_id}, target {target:.1f} °C in {ramp_sec:.0f}s"
        + (f", hold {hold_sec:.0f}s" if hold_sec else "")
    )
    lc._launch_owned_worker(tg._run, norm, owner)
    return {"status": "started", **norm}


def stop_control(run_id=None):
    with rt._lock:
        if run_id is not None and rt._state.get("durable_run_id") != run_id:
            return {"status": "not_running"}
        rt._stop_event.set()
    return {"status": "stopping"}
