"""Declarative specs: validation, start-up and preflight.

The steps run on ``automation.control.engine`` (shared with target runs).
"""

import datetime

from automation.control import engine
from automation.control import lifecycle as lc
from automation.control import preflight as pf
from automation.control import profiles as pr
from automation.control import runtime as rt
from automation.control.target import SPEC_STEP_TYPES


def _normalize_spec(cfg):
    cam_id = str(cfg.get("cam_id") or "").strip()
    if cam_id not in [f"cam{i}" for i in range(1, 7)]:
        raise ValueError("cam_id must be one of cam1..cam6")

    steps_in = cfg.get("steps") or []
    if not isinstance(steps_in, list) or not steps_in:
        raise ValueError("steps must be a non-empty list")

    safety = cfg.get("safety") or {}
    limits = rt.device_safety_limits()
    max_temp = rt._clamp(float(safety.get("max_temp_c") or limits["max_temp_c"]), 0.0, limits["max_temp_c"])
    max_current = rt._clamp(float(safety.get("max_current_a") or limits["max_current_a"]), 0.0, limits["max_current_a"])
    max_voltage = rt._clamp(float(safety.get("max_voltage_v") or limits["max_voltage_v"]), 0.0, limits["max_voltage_v"])
    max_power = rt._clamp(float(safety.get("max_power_w") or 12.0), 1.0, limits["max_power_w"])

    steps = []
    for i, s in enumerate(steps_in):
        if not isinstance(s, dict):
            raise ValueError(f"step {i + 1} must be an object")
        st = str(s.get("type") or "").strip()
        if st not in SPEC_STEP_TYPES:
            raise ValueError(f"step {i + 1}: type must be one of {list(SPEC_STEP_TYPES)}")
        step = {"type": st, "title": str(s.get("title") or st)}
        until = s.get("until") if isinstance(s.get("until"), dict) else {}
        until = dict(until)
        if s.get("duration_sec") is not None:
            until.setdefault("max_sec", s.get("duration_sec"))
        if until.get("max_sec") is not None:
            until["max_sec"] = rt._clamp(float(until["max_sec"]), 1.0, 7200.0)
        if st == "hold_power":
            if s.get("power_w") is None:
                raise ValueError(f"step {i + 1}: hold_power needs power_w")
            step["power_w"] = rt._clamp(float(s["power_w"]), 0.1, max_power)
        if st in ("ramp_temp", "hold_temp"):
            if s.get("target_c") is None:
                raise ValueError(f"step {i + 1}: {st} needs target_c")
            step["target_c"] = rt._clamp(float(s["target_c"]), 0.0, max_temp - 1.0)
        if st == "ramp_temp":
            step["duration_sec"] = rt._clamp(float(s.get("duration_sec") or 60.0), 5.0, 7200.0)
            # A ramp without an explicit end condition still needs a bound.
            until.setdefault("max_sec", step["duration_sec"] + 60.0)
        if st == "hold_temp":
            until.setdefault("max_sec", 60.0)
        if not until:
            # Never allow a step with no termination condition.
            until["max_sec"] = 300.0
        step["until"] = until
        steps.append(step)

    interval = rt.CONTROL_INTERVAL_SEC
    sample_sec = rt._clamp(float(cfg.get("sample_sec") or 10.0), 2.0, 120.0)
    tuning = rt._resolve_control_tuning()

    def step_budget(s):
        return float((s.get("until") or {}).get("max_sec") or s.get("duration_sec") or 0.0)

    # Monitor planned end = heat_sec + cool_sec. Keep them disjoint: unpowered
    # cool/wait time is the cool part, powered steps are the heat part.
    total_sec = sum(step_budget(s) for s in steps)
    cool_sec = sum(step_budget(s) for s in steps if s["type"] in ("cool", "wait"))
    heat_sec = max(0.0, total_sec - cool_sec)

    return {
        "mode": "spec",
        "name": str(cfg.get("name") or "experiment"),
        "cam_id": cam_id,
        "channel": str(cfg.get("channel") or "CH1"),
        "steps": steps,
        "max_temp_c": max_temp,
        "max_current_a": max_current,
        "max_voltage_v": max_voltage,
        "max_power_w": max_power,
        "sample_interval_sec": interval,
        "sample_sec": sample_sec,
        "cool_sec": cool_sec,
        "plan_id": cfg.get("plan_id") or None,
        "profile_name": cfg.get("profile_name") or None,
        "environment_note": str(cfg.get("environment_note") or "").strip() or None,
        "strategy": tuning["strategy"],
        "control_tuning": tuning,
        "heat_sec": max(heat_sec, 1.0),
    }


def start_spec(cfg, observer=None):
    rt._require_control_eligible()
    return lc._start_owned_run(_start_spec, cfg, observer)


def _start_spec(cfg, owner, observer=None):
    norm = _normalize_spec(cfg)

    targets = [s["target_c"] for s in norm["steps"] if s.get("target_c") is not None]
    pf_target = max(targets) if targets else max(norm["max_temp_c"] - 5.0, 1.0)
    ambient = pf._preflight({
        "cam_id": norm["cam_id"],
        "target_c": pf_target + 1.0,
        "max_temp_c": norm["max_temp_c"],
    })
    norm["ambient"] = ambient
    rt._check_start_cancelled()
    if observer and getattr(observer, "deadline", None) and rt.time.time() + 2 >= observer.deadline:
        raise RuntimeError("Approved time expired before the resistance probe")
    norm["probe_r"] = rt._probe_resistance(
        norm["channel"], norm["max_voltage_v"], norm["max_current_a"]
    )
    profiles = pr._load_profiles()
    requested_profile = norm.get("profile_name")
    if requested_profile:
        if requested_profile not in profiles:
            raise ValueError(f"Unknown active profile: {requested_profile}")
        warm = pr._choose_warm_profile(profiles, requested_profile, norm["probe_r"])
        if warm is None:
            raise ValueError(
                f"Profile '{requested_profile}' is invalid or does not match the current "
                f"cold resistance ({norm['probe_r']})"
            )
        norm["profile_selection_source"] = "agent"
    else:
        candidates = pr._active_matching_profiles(profiles, norm["probe_r"])
        if len(candidates) > 1:
            names = ", ".join(sorted(profile["name"] for profile in candidates))
            raise ValueError(
                "Multiple active profiles match this cold resistance; "
                f"select profile_name explicitly: {names}"
            )
        warm = candidates[0] if candidates else None
        norm["profile_selection_source"] = "auto" if warm else None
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
    # The profile's ambient is room temperature, not the pre-run specimen
    # temperature. On a hot start those differ; feedforward loss must use the
    # profile ambient or it will underpower the hold.
    norm["model_ambient"] = (
        float(warm.get("ambient_c")) if warm and warm.get("ambient_c") is not None
        else ambient
    )
    plan_estimates = []
    if warm:
        for step in norm["steps"]:
            if step.get("target_c") is None:
                continue
            ramp_sec = float(
                step.get("duration_sec")
                or (step.get("until") or {}).get("max_sec")
                or 60.0
            )
            estimate = rt._plan_estimate_for_profile(
                warm,
                float(step["target_c"]),
                ramp_sec,
                float(norm["max_power_w"]),
                float(ambient),
                float(norm["max_temp_c"]),
            )
            plan_estimates.append(estimate)
            if not estimate["feasible"]:
                detail = "; ".join(estimate.get("warnings") or [])
                raise ValueError(
                    f"Plan is physically infeasible for step '{step['title']}': {detail}"
                )
    norm["plan_estimate"] = plan_estimates or None

    rt._check_start_cancelled()
    if observer:
        resistance = norm["probe_r"]
        low, high = observer.expected_resistance_ohm
        post_state = rt.verify_output_off(norm["channel"])
        if post_state["state"] != "off":
            rt.power_ctrl.write_channel_params(norm["channel"], 0, 0, False)
            raise RuntimeError(
                "Cannot verify DC output is off after the resistance probe "
                f"(readback: {post_state['state']}, {post_state['voltage_v']} V / "
                f"{post_state['current_a']} A)"
            )
        if resistance is None or not low <= resistance <= high:
            raise RuntimeError(f"Heater resistance probe did not read within {low}–{high} ohm: {resistance}")
    with rt._lock:
        rt._state.update({
            "running": True,
            "phase": "starting",
            "run_id": None,
            "mode": "spec",
            "cam_id": norm["cam_id"],
            "channel": norm["channel"],
            "target_c": targets[-1] if targets else None,
            "ramp_sec": None,
            "hold_sec": None,
            "elapsed": 0.0,
            "temp_set": None,
            "temp": round(ambient, 2),
            "error": None,
            "voltage": None,
            "current": None,
            "power": None,
            "i_cmd": None,
            "profile_name": norm.get("profile_name"),
            "probe_r": round(norm["probe_r"], 3) if norm["probe_r"] else None,
            "known_profile": norm["known_profile"],
            "profile_selection_source": norm.get("profile_selection_source"),
            "plan_estimate": norm.get("plan_estimate"),
            "strategy": norm["strategy"],
            "control_tuning": norm["control_tuning"],
            "recording": True,
            "monitor_plan": None,
            "spec_name": norm["name"],
            "spec_step": None,
            "spec_step_index": None,
            "spec_steps_total": len(norm["steps"]),
            "message": f"starting {norm['name']} ({len(norm['steps'])} steps) from {ambient:.1f} °C",
            "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
        })
    print(f"[Experiment spec] started '{norm['name']}': {len(norm['steps'])} steps on {norm['cam_id']}")
    lc._launch_owned_worker(_run_spec, norm, owner, observer)
    return {"status": "started", **norm}


def _run_spec(cfg, observer=None):
    """Run a normalized spec on the step engine; returns its summary."""
    return engine.run(cfg, observer)
