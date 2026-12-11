"""Target-temperature runs: compile to steps, run on the engine, report.

A target run ("heat to T in ramp_sec, hold hold_sec, cool cool_sec") is the
step list ``ramp_temp`` (from the start temperature, with the bounded catch-up
slope and the target + 1.5 °C overshoot guard) and ``hold_temp``, executed by
``automation.control.engine``. This module keeps what is specific to target
runs: the compilation, the target-run summary (reach/hold/overshoot metrics,
profile candidate) and the run-history record the agent learns from.
"""

import datetime
import math

from automation.control import engine
from automation.control import profiles as pr
from automation.control import runtime as rt

SPEC_STEP_TYPES = ("hold_power", "ramp_temp", "hold_temp", "cool", "wait")
OVERSHOOT_GUARD_MARGIN_C = 1.5


def initial_current(cfg):
    """A gentle first command for a model-free start; never above the cap."""
    target = cfg["target_c"]
    ambient = float(cfg["ambient"])
    ramp_sec = cfg["ramp_sec"]
    max_power = cfg["max_power_w"]
    probe_r = cfg.get("probe_r")
    warm = cfg.get("warm_model")
    has_model = bool(warm and warm.get("c_thermal_j_per_k") and warm.get("k_loss_w_per_k"))
    slope_set = (target - ambient) / ramp_sec if ramp_sec > 0 else 0.0
    if has_model and ramp_sec > 0:
        # Feedforward at t=0: only the thermal mass has to be driven so far.
        initial_power = rt._clamp(warm["c_thermal_j_per_k"] * slope_set, 0.5, max_power)
    else:
        initial_power = min(5.0, max_power)
    if probe_r and probe_r > 0.05:
        i_cmd = rt._clamp(math.sqrt(initial_power / probe_r), 0.05, min(2.0, cfg["max_current_a"]))
    else:
        i_cmd = min(0.5, cfg["max_current_a"])
    return i_cmd, initial_power, has_model


def compile_steps(cfg):
    """The engine configuration for a normalized target-run ``cfg``."""
    target = float(cfg["target_c"])
    ramp_sec = float(cfg["ramp_sec"])
    hold_sec = float(cfg["hold_sec"])
    steps = [{
        "type": "ramp_temp", "title": "ramp", "phase": "ramp",
        "target_c": target, "duration_sec": ramp_sec,
        "start_c": float(cfg["ambient"]), "catchup": True,
        "guard_margin_c": OVERSHOOT_GUARD_MARGIN_C, "end_at_sec": ramp_sec,
        # A tick exactly at ramp_sec still belongs to the ramp when a hold follows.
        "end_inclusive": hold_sec > 0,
    }]
    if hold_sec > 0:
        steps.append({
            "type": "hold_temp", "title": "hold", "phase": "hold",
            "target_c": target, "guard_margin_c": OVERSHOOT_GUARD_MARGIN_C,
            "end_at_sec": ramp_sec + hold_sec,
        })
    i0, _power, _model = initial_current(cfg)
    return {
        **cfg,
        "steps": steps,
        "report": "target",
        "initial_current_a": i0,
        "passive_cool_sec": float(cfg.get("cool_sec") or 0.0),
        "boundary_samples": False,
        "heat_sec": ramp_sec + hold_sec,
    }


def _run(cfg):
    """Run a normalized target configuration (``controller._start_control``)."""
    ambient = float(cfg["ambient"])
    probe_r = cfg.get("probe_r")
    tuning = cfg.get("control_tuning") or rt._resolve_control_tuning(
        cfg.get("strategy"), cfg.get("temp_filter_samples"), cfg.get("max_power_slew_w_per_s"),
    )
    cfg = {**cfg, "control_tuning": tuning}
    i0, initial_power, has_model = initial_current(cfg)

    def update(**kw):
        with rt._lock:
            rt._state.update(kw)
            rt._state["last_update"] = datetime.datetime.now().isoformat(timespec="seconds")

    update(phase="probing", temp=ambient, message=f"Initial temperature {ambient:.1f} °C")
    update(message=(f"Load resistance ~ {probe_r:.2f} ohm" if probe_r else "Load resistance unknown"))
    strategy = tuning["strategy"]
    update(phase="ramp", i_cmd=round(i0, 3), strategy=strategy, control_tuning=tuning,
           message=(f"{strategy} controller; feedforward {initial_power:.1f} W initial"
                    if has_model else f"{strategy} controller; learning the specimen"))
    return engine.run(compile_steps(cfg), report=(build_summary, record_history))


def build_summary(result):
    """The target-run summary from an engine result."""
    cfg = result["cfg"]
    samples = result["samples"]
    run_id = result["run_id"]
    csv_path = result["csv_path"]
    stop_reason = result["stop_reason"]
    stop_temp_raw = result["stop_temp_raw"]
    stop_elapsed_sec = result["stop_elapsed_sec"]
    ambient = result["ambient"]
    probe_r = result["probe_r"]
    tuning = result["tuning"]
    strategy = result["strategy"]
    model = result["model"]
    feedforward_initial_profile = result["feedforward_initial_profile"]
    start = result["start"]
    control_loop_end = result["control_loop_end"]
    cooling_actual_sec = result["cooling_actual_sec"]
    run_started_at = result["run_started_at"]
    finished_at = result["finished_at"]
    cam_id = cfg["cam_id"]
    target = cfg["target_c"]
    ramp_sec = cfg["ramp_sec"]
    hold_sec = cfg["hold_sec"]
    cool_sec = cfg.get("cool_sec", 0.0)
    max_power = cfg["max_power_w"]
    max_voltage = cfg["max_voltage_v"]
    profile_name = cfg.get("profile_name")
    known_profile = cfg.get("known_profile")
    profile_selection_source = cfg.get("profile_selection_source")
    plan_estimate = cfg.get("plan_estimate")
    sample_sec = cfg.get("sample_sec", 10.0)
    request_started_at = cfg.get("request_started_at") or run_started_at.isoformat(timespec="seconds")
    shadow = result["shadow"]
    monitor = result["monitor"]
    # ---- profile candidate (never auto-active; the agent promotes it) ----
    c_thermal, k_loss, r2 = rt._fit_thermal_model(samples, ambient if ambient is not None else 0.0)
    profile_default = profile_name or (f"specimen_r{probe_r:.0f}" if probe_r else f"specimen_{run_id}")
    # The accepted raw OCR reading is the measurement of record. The median
    # control value is internal and must not decide whether the target was met.
    accepted = [
        s for s in samples
        if s.get("valid", True) and s.get("temp_raw", s.get("temp")) is not None
    ]
    temps = [float(s.get("temp_raw", s["temp"])) for s in accepted]
    rise = (max(temps) - ambient) if (temps and ambient is not None) else 0.0
    target_reached = bool(temps and max(temps) >= target)
    profile = {
        "name": profile_default,
        "mode": "learned",
        "cam_id": cam_id,
        "ambient_c": ambient,
        "environment_note": cfg.get("environment_note"),
        "r_cold_ohm": round(probe_r, 3) if probe_r else None,
        "target_c": target,
        "target_reached": target_reached,
        "ramp_sec": ramp_sec,
        "temp_start_c": temps[0] if temps else None,
        "temp_end_c": temps[-1] if temps else None,
        "rise_c": round(rise, 2),
        "c_thermal_j_per_k": c_thermal,
        "k_loss_w_per_k": k_loss,
        "tau_sec": (c_thermal / k_loss) if (c_thermal and k_loss) else None,
        "fit_r2": r2,
        "samples": len(samples),
        "run_id": run_id,
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "active": False,
        "saved_by_agent": False,
        "profile_reviewed": False,
        "profile_decision": None,
        "fit_valid": bool(
            stop_reason == "completed"
            and c_thermal and k_loss and r2 is not None and r2 >= 0.75
            and 1.0 <= c_thermal <= 1e7 and 1e-5 <= k_loss <= 100.0
            and rise >= 10.0
        ),
    }
    if profile["fit_valid"] and probe_r:
        # Data is a candidate only if it is compatible with at least one active
        # profile at the same cold resistance. The agent decides whether it is
        # better and whether to replace that profile.
        if not pr._candidate_consistency(profile, pr._load_profiles()):
            profile["fit_valid"] = False
            profile["note"] = (
                "fit is inconsistent with every active profile at the same cold resistance"
            )
    if profile["fit_valid"]:
        if k_loss:
            profile["max_steady_c_at_power"] = (ambient or 0.0) + (max_power / k_loss)
        profile["note"] = (
            "profile candidate; not active until the agent promotes it"
            + ("" if target_reached else "; strict target not reached")
        )
    elif "note" not in profile:
        if stop_reason != "completed":
            profile["note"] = (
                f"not a profile candidate: run did not complete (stop_reason={stop_reason})"
            )
        else:
            profile["note"] = "low-confidence fit; not a profile candidate"

    control_period = None
    if len(samples) > 1:
        control_period = round(
            (samples[-1]["elapsed"] - samples[0]["elapsed"]) / (len(samples) - 1), 3
        )

    first_sample = samples[0] if samples else {}
    final_sample = samples[-1] if samples else {}
    first_powered = next(
        (s for s in samples if abs(s["v_meas"]) > 0.5 or abs(s["i_meas"]) > 0.01), None
    )
    target_strict = next(
        (s for s in accepted if float(s.get("temp_raw", s["temp"])) >= target), None
    )
    closest = min(
        accepted,
        key=lambda s: abs(float(s.get("temp_raw", s["temp"])) - target),
        default=None,
    )
    closest_temp = (
        float(closest.get("temp_raw", closest["temp"])) if closest is not None else None
    )
    peak_sample = (
        max(accepted, key=lambda s: float(s.get("temp_raw", s["temp"])))
        if accepted else None
    )
    peak_temp = (
        float(peak_sample.get("temp_raw", peak_sample["temp"]))
        if peak_sample is not None else None
    )
    final_raw_value = final_sample.get("temp_raw")
    if final_raw_value is None:
        final_raw_value = final_sample.get("temp")
    final_raw = float(final_raw_value) if final_raw_value is not None else None
    target_reached_final = bool(final_raw is not None and final_raw >= target)
    hold_stats = rt._hold_stability(samples, target, hold_sec, final_raw)
    target_held = hold_stats["target_held"]
    time_at_or_above = 0.0
    for previous, current in zip(samples, samples[1:]):
        if not previous.get("valid", True):
            continue
        raw = previous.get("temp_raw", previous.get("temp"))
        if raw is not None and float(raw) >= target:
            time_at_or_above += max(0.0, float(current["elapsed"]) - float(previous["elapsed"]))
    power_cap_hits = sum(
        1 for sample in samples
        if sample.get("power") is not None
        and max_power > 0
        and float(sample["power"]) >= max_power * 0.95
    )
    max_error_value = max((abs(s["error"]) for s in samples if s.get("error") is not None), default=0.0)
    drop_count = 0
    for previous, current in zip(samples, samples[1:]):
        if not previous.get("valid", True) or not current.get("valid", True):
            continue
        previous_raw = previous.get("temp_raw", previous.get("temp"))
        current_raw = current.get("temp_raw", current.get("temp"))
        if previous_raw is None or current_raw is None:
            continue
        dt = float(current["elapsed"]) - float(previous["elapsed"])
        if (dt <= 10.0 and float(current_raw) < float(previous_raw) - 1.0
                and float(previous.get("power") or 0.0) > 1.0):
            drop_count += 1
    quality_flags = []
    if r2 is not None and r2 < 0.95:
        quality_flags.append("weak_fit")
    if drop_count >= 2:
        quality_flags.append("temperature_drop_under_power")
    if max_error_value > 7.0:
        quality_flags.append("tracking_error_high")
    if power_cap_hits >= 3:
        quality_flags.append("power_cap_saturated")
    if overshoot_c_value := (max(0.0, peak_temp - target) if peak_temp is not None else 0.0):
        if overshoot_c_value > 3.0:
            quality_flags.append("overshoot")
    if target_reached and not target_reached_final:
        quality_flags.append("transient_target")
    if not target_reached_final:
        quality_flags.append("final_target_missed")
    if target_held is False:
        quality_flags.append("hold_not_stable")
    if cfg.get("environment_note"):
        quality_flags.append("declared_disturbance")
    profile["quality_flags"] = quality_flags
    profile["conditions"] = cfg.get("environment_note")
    profile["disturbance_detected"] = (
        "temperature_drop_under_power" in quality_flags
        or "tracking_error_high" in quality_flags
        or "declared_disturbance" in quality_flags
    )
    profile["reliable"] = bool(
        profile.get("fit_valid")
        and "weak_fit" not in quality_flags
        and "temperature_drop_under_power" not in quality_flags
        and "tracking_error_high" not in quality_flags
    )
    if profile.get("fit_valid") and not profile["reliable"]:
        profile["note"] = (
            "profile candidate is not reliable for promotion: "
            + ", ".join(quality_flags)
        )
    try:
        request_dt = datetime.datetime.fromisoformat(str(request_started_at))
    except Exception:
        request_dt = run_started_at
    total_duration = max(0.0, (finished_at - request_dt).total_seconds())
    setup_sec = max(0.0, (run_started_at - request_dt).total_seconds())
    control_total = (
        max(0.0, control_loop_end - start) if (control_loop_end is not None and start is not None) else None
    )
    accounted_sec = setup_sec + (control_total or 0.0) + cooling_actual_sec
    finalization_sec = max(0.0, total_duration - accounted_sec)
    summary = {
        "run_id": run_id,
        "stop_reason": stop_reason,
        "stop_temp_c": round(stop_temp_raw, 3) if stop_temp_raw is not None else None,
        "stop_elapsed_sec": round(stop_elapsed_sec, 3) if stop_elapsed_sec is not None else None,
        "target_c": target,
        "ambient_c": ambient,
        "environment_note": cfg.get("environment_note"),
        "ramp_sec": ramp_sec,
        "hold_sec": hold_sec,
        "cool_sec": cool_sec,
        "max_power_w": max_power,
        "strategy": strategy,
        "control_tuning": tuning,
        "temp_filter_samples": tuning["temp_filter_samples"],
        "max_power_slew_w_per_s": tuning["max_power_slew_w_per_s"],
        "feedforward_initial_profile": feedforward_initial_profile,
        "feedforward_profile": model["name"] if model else None,
        "feedforward_final_profile": model["name"] if model else None,
        "feedforward_model": model,
        "known_profile": known_profile,
        "profile_selection_source": profile_selection_source,
        "plan_estimate": plan_estimate,
        "probe_r": round(probe_r, 3) if probe_r else None,
        "final_temp": final_sample.get("temp"),
        "final_temp_raw": final_sample.get("temp_raw"),
        "final_temp_control": final_sample.get("temp_control"),
        "max_temp": max((s["temp"] for s in samples), default=None),
        "max_temp_raw": max((s.get("temp_raw", s["temp"]) for s in samples), default=None),
        "max_temp_control": max(
            (s.get("temp_control", s["temp"]) for s in samples), default=None
        ),
        "max_error": max((abs(s["error"]) for s in samples), default=None),
        "target_reached": target_reached,
        "target_reached_any": target_reached,
        "target_reached_at_sec": round(target_strict["elapsed"], 3) if target_strict else None,
        "target_reached_temp": (
            float(target_strict.get("temp_raw", target_strict["temp"]))
            if target_strict else None
        ),
        "target_reached_final": target_reached_final,
        "target_held": target_held,
        "target_held_final": hold_stats["target_held_final"],
        "target_held_stable": hold_stats["target_held_stable"],
        "hold_band_c": hold_stats["hold_band_c"],
        "hold_sample_count": hold_stats["hold_sample_count"],
        "hold_min_temp_c": hold_stats["hold_min_temp_c"],
        "hold_max_temp_c": hold_stats["hold_max_temp_c"],
        "hold_max_deviation_c": hold_stats["hold_max_deviation_c"],
        "peak_temp_c": round(peak_temp, 3) if peak_temp is not None else None,
        "peak_elapsed_sec": round(peak_sample["elapsed"], 3) if peak_sample is not None else None,
        "overshoot_c": round(max(0.0, peak_temp - target), 3) if peak_temp is not None else None,
        "time_at_or_above_target_sec": round(time_at_or_above, 3),
        "power_cap_saturated": power_cap_hits >= 3,
        "power_cap_hit_samples": power_cap_hits,
        "closest_to_target_temp_c": round(closest_temp, 3) if closest_temp is not None else None,
        "closest_to_target_elapsed_sec": (
            round(closest["elapsed"], 3) if closest is not None else None
        ),
        "closest_to_target_delta_c": (
            round(closest_temp - target, 3) if closest_temp is not None else None
        ),
        "samples": len(samples),
        "control_samples": len(samples),
        "control_period_sec": control_period,
        "control_elapsed_sec": final_sample.get("elapsed"),
        "control_total_sec": round(control_total, 3) if control_total is not None else None,
        "setup_sec": round(setup_sec, 3),
        "cooling_actual_sec": round(cooling_actual_sec, 3),
        "finalization_sec": round(finalization_sec, 3),
        "total_duration_sec": round(total_duration, 3),
        "started_at": request_dt.isoformat(timespec="seconds"),
        "control_started_at": run_started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "voltage_set_v": max_voltage,
        "start_voltage_set_v": max_voltage,
        "final_voltage_set_v": max_voltage,
        "initial_voltage_measured_v": first_sample.get("v_meas"),
        "first_energized_voltage_v": first_powered.get("v_meas") if first_powered else None,
        "final_voltage_measured_v": final_sample.get("v_meas"),
        "max_voltage_measured_v": max((s["v_meas"] for s in samples), default=None),
        "initial_current_a": first_sample.get("i_meas"),
        "first_energized_current_a": first_powered.get("i_meas") if first_powered else None,
        "final_current_a": final_sample.get("i_meas"),
        "peak_power_w": max((s["power"] for s in samples), default=None),
        **shadow,
        "profile_candidate": profile,
        **monitor,
        "monitor_sample_sec": sample_sec,
        "agent_decisions": list(rt._agent_decisions),
        "agent_phase": rt._agent_decisions[-1]["decision"] if rt._agent_decisions else None,
        "csv": csv_path,
    }
    return summary


def record_history(result, summary):
    """Record the outcome as cross-round experience for the agent."""
    cfg = result["cfg"]
    profile = summary["profile_candidate"]
    probe_r = result["probe_r"]
    stop_reason = result["stop_reason"]
    samples = result["samples"]
    target = cfg["target_c"]
    ramp_sec = cfg["ramp_sec"]
    max_power = cfg["max_power_w"]
    strategy = result["strategy"]
    run_id = result["run_id"]
    run_valid = bool(
        stop_reason == "completed"
        and summary["target_reached"]
    )
    pr._append_run_history({
        "run_id": run_id,
        "profile_used": profile["name"],
        "profile_name": profile["name"],
        "profile_fit_valid": profile["fit_valid"],
        "profile_active": False,
        "profile_saved": False,
        "r_cold_ohm": round(probe_r, 3) if probe_r else None,
        "target_c": target,
        "ramp_sec": ramp_sec,
        "max_power_w": max_power,
        "strategy": strategy,
        "final_temp": summary["final_temp_raw"],
        "max_error": summary["max_error"],
        "stop_reason": stop_reason,
        "stop_temp_c": summary["stop_temp_c"],
        "stop_elapsed_sec": summary["stop_elapsed_sec"],
        "target_reached": summary["target_reached"],
        "control_samples": len(samples),
        "total_duration_sec": summary["total_duration_sec"],
        "final_voltage_measured_v": summary["final_voltage_measured_v"],
        "peak_power_w": summary["peak_power_w"],
        "monitor_plan": summary["monitor_plan"],
        "valid": run_valid,
        "note": (
            None if run_valid else
            f"completed={stop_reason == 'completed'}, target_reached={summary['target_reached']}, "
            f"profile fit_valid={profile['fit_valid']} (not active until agent promotion)"
        ),
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
    })
