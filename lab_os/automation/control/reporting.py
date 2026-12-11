"""Status, supervision and run-reporting projections."""

import copy
import datetime
import math
import time

from automation.control import profiles as pr
from automation.control import runtime as rt


def _reset_supervision():
    with rt._lock:
        rt._supervision_samples.clear()
        rt._agent_decisions.clear()


def finalize_temperature_run(run_id=None):
    """Finalize a run for reporting only after its profile decision is recorded."""
    with rt._lock:
        target_id = str(run_id or rt._last_result.get("run_id") or "").strip()
    if not target_id or not pr.RUN_ID_RE.fullmatch(target_id):
        raise ValueError("No completed temperature run is available to finalize")
    summary = pr._read_run_summary(target_id)
    candidate = summary.get("profile_candidate")
    if candidate and candidate.get("profile_reviewed") is not True:
        raise ValueError(
            "Profile decision pending; call tool_update_thermal_profile before finalizing the report"
        )
    # A missed target must be diagnosed before the run is signed off. The
    # diagnosis tool records this decision automatically; a prose explanation
    # alone is not enough for the audit trail.
    if summary.get("target_reached_final") is False or summary.get("target_held") is False:
        decisions = summary.get("agent_decisions") or []
        diagnosed = any(
            isinstance(item, dict)
            and str(item.get("decision") or "").strip().lower() == "diagnose"
            for item in decisions
        )
        if not diagnosed:
            raise ValueError(
                "Target not reached or hold was not stable; call "
                "tool_runs (action=control_diagnose) and present its evidence before "
                "finalizing the report"
            )
    summary["agent_phase"] = "finalized"
    summary["report_finalized"] = True
    pr._write_run_summary(summary)
    with rt._lock:
        if rt._last_result.get("run_id") == target_id:
            rt._last_result["agent_phase"] = "finalized"
            rt._last_result["report_finalized"] = True
    return {"status": "finalized", "run_id": target_id}


def record_agent_decision(decision, reason, run_id=None):
    """Persist a supervised experiment-level decision for audit."""
    decision = str(decision or "").strip()
    reason = str(reason or "").strip()
    if not decision or not reason:
        raise ValueError("decision and reason are required")
    record = {
        "decision": decision,
        "reason": reason,
        "at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    with rt._lock:
        rt._agent_decisions.append(record)
        # While a run is active, audit decisions against that run, never the
        # previous completed run. The old fallback wrote a new run's decisions
        # into the last finished summary.
        active_id = rt._state.get("run_id") if rt._state.get("running") else None
        if run_id:
            target_id = str(run_id).strip()
        elif active_id:
            target_id = str(active_id).strip()
        elif rt._state.get("running"):
            # Running but the worker has not published its id yet. Keep the
            # decision in the in-memory list; the completed summary picks it
            # up, but do not attribute it to an unrelated older run.
            target_id = ""
        else:
            target_id = str(rt._last_result.get("run_id") or "").strip()
    if target_id and pr.RUN_ID_RE.fullmatch(target_id):
        try:
            summary = pr._read_run_summary(target_id)
            summary["agent_decisions"] = list(rt._agent_decisions)
            summary["agent_phase"] = decision
            pr._write_run_summary(summary)
            if rt._last_result.get("run_id") == target_id:
                rt._last_result["agent_decisions"] = list(rt._agent_decisions)
                rt._last_result["agent_phase"] = decision
        except Exception:
            pass
    result = {"status": "recorded", "run_id": target_id or None, "decision": decision}
    # discard_profile is a profile decision too: apply it the same way as
    # tool_update_thermal_profile(action=discard), so the finalize gate opens.
    # (Otherwise the agent records discard_profile, finalize stays blocked,
    # and it loops on the profile tool.)
    if decision == "discard_profile" and target_id and pr.RUN_ID_RE.fullmatch(target_id):
        try:
            candidate = pr._read_run_summary(target_id).get("profile_candidate")
        except Exception:
            candidate = None
        if isinstance(candidate, dict) and candidate and candidate.get("profile_reviewed") is not True:
            pr.promote_profile(target_id, "discard", reason=reason)
            result["profile_decision"] = "discard"
    return result


def _record_supervision(row, max_power, phase=None):
    """Keep a short rolling window for experiment-level supervision."""
    with rt._lock:
        rt._supervision_samples.append({
            "elapsed": float(row.get("elapsed") or 0.0),
            "phase": phase or row.get("phase") or row.get("step_type") or "unknown",
            "temp_set": row.get("temp_set"),
            "temp": row.get("temp"),
            "temp_raw": row.get("temp_raw", row.get("temp")),
            "temp_control": row.get("temp_control", row.get("temp")),
            "error": row.get("error"),
            "power": row.get("power"),
            "v_meas": row.get("v_meas"),
            "i_meas": row.get("i_meas"),
            "i_set": row.get("i_set"),
            "mode": row.get("mode"),
            "valid": row.get("valid", True),
            "max_power": float(max_power or 0.0),
        })
        if len(rt._supervision_samples) > 300:
            del rt._supervision_samples[:-300]


def get_supervision(window_sec=20):
    """Return a windowed, decision-oriented view of the current run.

    This is deliberately an aggregate, not a replacement for the controller's
    2 s loop. It gives the agent enough evidence to decide continue/watch/stop.
    """
    try:
        window_sec = max(5, min(120, int(round(float(window_sec or 20)))))
    except (TypeError, ValueError):
        window_sec = 20
    with rt._lock:
        samples = list(rt._supervision_samples)
        state = dict(rt._state)
    if not samples:
        return {
            "running": bool(state.get("running")),
            "phase": state.get("phase"),
            "target_c": state.get("target_c"),
            "message": "No control samples yet",
            "window_sec": window_sec,
            "sample_count": 0,
            "flags": {},
            "reasons": [],
            "recommendation": "continue" if state.get("running") else "finished",
        }
    last = samples[-1]
    state_phase = str(state.get("phase") or "")
    # The control loop stops sampling once passive cooling starts (and during a
    # stop), so the newest control window would otherwise describe the run as if
    # it were still holding. Say so instead of repeating a frozen snapshot.
    stale = bool(state_phase and state_phase != str(last.get("phase") or ""))
    cutoff = float(last["elapsed"]) - window_sec
    window = [s for s in samples if float(s["elapsed"]) >= cutoff]
    if not window:
        window = samples[-1:]
    first = window[0]
    elapsed_span = max(1e-6, float(last["elapsed"]) - float(first["elapsed"]))
    raw_values = [float(s["temp_raw"]) for s in window if s.get("temp_raw") is not None]
    errors = [float(s["error"]) for s in window if s.get("error") is not None]
    powers = [float(s["power"]) for s in window if s.get("power") is not None]
    valid_count = sum(1 for s in window if s.get("valid", True))
    max_power = float(last.get("max_power") or 0.0)
    peak_power = max(powers) if powers else None
    rate = ((raw_values[-1] - raw_values[0]) / elapsed_span) if len(raw_values) >= 2 else None
    high_error = sum(1 for value in errors if abs(value) > 5.0)
    cap_hits = sum(1 for value in powers if max_power > 0 and value >= max_power * 0.95)
    phase = str(last.get("phase") or state.get("phase") or "")
    if stale and state_phase:
        phase = state_phase
    power_on = bool(powers and powers[-1] > 0.5)
    temp_falling = bool(rate is not None and rate < -0.05 and power_on)
    flags = {
        "tracking_error_high": high_error >= 3,
        "power_cap_saturated": cap_hits >= 3,
        "temp_falling_while_heating": temp_falling,
        "ocr_invalid": valid_count < len(window),
        "error_worsening": bool(len(errors) >= 2 and abs(errors[-1]) > abs(errors[0]) + 1.0),
        "window_too_short": len(window) < 3,
    }
    reasons = []
    if flags["tracking_error_high"]:
        reasons.append(f"|error| > 5 °C for {high_error}/{len(errors)} samples")
    if flags["power_cap_saturated"]:
        reasons.append(f"power at >=95% of the {max_power:.1f} W cap for {cap_hits} samples")
    if flags["temp_falling_while_heating"]:
        reasons.append(f"temperature is falling ({rate:.2f} °C/s) while power is on")
    if flags["ocr_invalid"]:
        reasons.append(f"{len(window) - valid_count} invalid OCR samples in the window")
    if flags["error_worsening"]:
        reasons.append("absolute tracking error is worsening")
    if stale:
        reasons.append(
            f"control samples are from the {last.get('phase')} phase; the run is now {state_phase}")
    target = state.get("target_c")
    eta = None
    if target is not None and raw_values and rate is not None and rate > 0.01:
        eta = max(0.0, (float(target) - raw_values[-1]) / rate)
    recommendation = "continue"
    if stale:
        recommendation = "continue" if state.get("running") else "finished"
    elif flags["temp_falling_while_heating"] and (flags["tracking_error_high"] or flags["power_cap_saturated"]):
        recommendation = "consider_stop"
    elif any(flags.values()):
        recommendation = "watch"
    return {
        "running": bool(state.get("running")),
        "phase": phase,
        "stale": stale,
        "run_phase": state_phase or None,
        "run_elapsed_sec": state.get("elapsed_sec"),
        "target_c": target,
        "elapsed_sec": round(float(
            state["elapsed_sec"] if stale and state.get("elapsed_sec") is not None
            else last["elapsed"]), 2),
        "current_temp_c": last.get("temp_raw"),
        "current_control_temp_c": last.get("temp_control"),
        "setpoint_c": last.get("temp_set"),
        "last_error_c": last.get("error"),
        "window_sec": window_sec,
        "sample_count": len(window),
        "window_start_sec": round(float(first["elapsed"]), 2),
        "window_end_sec": round(float(last["elapsed"]), 2),
        "temp_rate_c_per_sec": round(rate, 3) if rate is not None else None,
        "error_first_c": errors[0] if errors else None,
        "error_last_c": errors[-1] if errors else None,
        "power_last_w": powers[-1] if powers else None,
        "power_peak_w": peak_power,
        "power_cap_w": max_power,
        "power_cap_ratio": round(peak_power / max_power, 3) if (peak_power is not None and max_power > 0) else None,
        "mode": last.get("mode"),
        "valid_samples": valid_count,
        "eta_sec": round(eta, 1) if eta is not None else None,
        "flags": flags,
        "reasons": reasons,
        "recommendation": recommendation,
    }


def _show_temperature(value, interval=2.0):
    """Publish an accepted reading for the dashboard on the active sampling clock."""
    with rt._lock:
        reading = value if value is not None and math.isfinite(value) else None
        rt._live_reading = (reading, rt.time.monotonic() + max(10.0, 2 * interval))


def get_live_temperatures():
    with rt._lock:
        if not rt._state["running"] or not rt._state["cam_id"]:
            return {}
        value, expiry = rt._live_reading
        return {rt._state["cam_id"]: value if rt.time.monotonic() <= expiry else None}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def get_last_vlm_error():
    return rt._last_vlm_error.get("message")


def get_status():
    with rt._lock:
        return copy.deepcopy(rt._state)


def get_history():
    return pr.get_run_history()


def _public_result(result):
    """Hide internal filtered/control temperature variants from agent reports.

    The controller keeps the median and asymmetric control readings in its CSV
    and internal summary for debugging, but the user-facing result exposes one
    measured final temperature.
    """
    if not result:
        return {}
    public = copy.deepcopy(result)
    final_temp = public.pop("final_temp_raw", public.get("final_temp"))
    public.pop("final_temp_control", None)
    if final_temp is not None:
        public["final_temp"] = final_temp
    max_temp = public.pop("max_temp_raw", public.get("max_temp"))
    public.pop("max_temp_control", None)
    if max_temp is not None:
        public["max_temp"] = max_temp
    return public


def get_last_result():
    with rt._lock:
        return _public_result(rt._last_result)

