"""Pure decisions for the multi-round heat/cool loop.

Kept free of hardware, VLM and database imports so the trigger logic can be
tested without a lab. ``normalize_loop_plan`` also owns the flat-to-structured
round mapping, so the agent only has to describe intent.
"""

import datetime

TRIGGER_CONSECUTIVE = 3  # consecutive readings within eps count as "stable"

SHARED_FIELDS = (
    "cam", "heat_sec", "cool_sec", "heat_to", "cool_to",
    "heat_max_sec", "cool_max_sec", "anomaly_below",
    "stop_sec", "stop_below", "stop_above",
)
START_FIELDS = ("start_below", "start_above", "start_stable", "rest_sec", "start_at")


def triggered(history, target, direction):
    if target is None or not history:
        return False
    last = history[-1]
    if direction == "below":
        return last <= target
    return last >= target


def temp_stable(history, eps=0.3):
    if len(history) < TRIGGER_CONSECUTIVE:
        return False
    recent = history[-TRIGGER_CONSECUTIVE:]
    return max(recent) - min(recent) <= eps


def clock_reached(time_str, now=None):
    try:
        parts = str(time_str).strip().split(":")
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        s = int(parts[2]) if len(parts) > 2 else 0
    except (ValueError, AttributeError, IndexError):
        return True
    now = now or datetime.datetime.now()
    target = now.replace(hour=h, minute=m, second=s, microsecond=0)
    return now >= target


def cond_met(cond, history, elapsed, now=None):
    if not cond:
        return False
    if cond.get("immediate"):
        return True
    if cond.get("temp_below") is not None:
        return triggered(history, cond["temp_below"], "below")
    if cond.get("temp_above") is not None:
        return triggered(history, cond["temp_above"], "above")
    if cond.get("temp_stable"):
        return temp_stable(history)
    if cond.get("start_at") is not None:
        return clock_reached(cond["start_at"], now=now)
    if cond.get("rest_after_prev_sec") is not None:
        return elapsed >= cond["rest_after_prev_sec"]
    if cond.get("duration_sec") is not None:
        return elapsed >= cond["duration_sec"]
    return False


def phase_done(phase_cfg, elapsed, history, direction):
    mode = phase_cfg.get("mode", "time")
    if mode == "time":
        return elapsed >= phase_cfg.get("duration_sec", 0)

    if triggered(history, phase_cfg.get("target"), direction):
        return True
    max_sec = phase_cfg.get("max_sec")
    return bool(max_sec) and elapsed >= max_sec


def phase_sec(phase_cfg):
    if not phase_cfg:
        return 0
    return phase_cfg.get("duration_sec", phase_cfg.get("max_sec", 0))


def _flat_round(raw):
    """Map the agent-facing flat round fields to the executor shape."""
    round_cfg = {}
    if raw.get("cam"):
        round_cfg["cam"] = raw["cam"]
    if raw.get("heat_to") is not None:
        round_cfg["heat"] = {
            "mode": "temp", "target": raw["heat_to"],
            "max_sec": raw.get("heat_max_sec") or 600,
        }
    elif raw.get("heat_sec") is not None:
        round_cfg["heat"] = {"mode": "time", "duration_sec": raw["heat_sec"]}
    if raw.get("cool_to") is not None:
        round_cfg["cool"] = {
            "mode": "temp", "target": raw["cool_to"],
            "max_sec": raw.get("cool_max_sec") or 600,
        }
    elif raw.get("cool_sec") is not None:
        round_cfg["cool"] = {"mode": "time", "duration_sec": raw["cool_sec"]}

    start = {}
    if raw.get("start_below") is not None:
        start["temp_below"] = raw["start_below"]
    if raw.get("start_above") is not None:
        start["temp_above"] = raw["start_above"]
    if raw.get("start_stable") is not None:
        start["temp_stable"] = bool(raw["start_stable"])
    if raw.get("start_at") is not None:
        start["start_at"] = raw["start_at"]
    if raw.get("rest_sec") is not None:
        start["rest_after_prev_sec"] = raw["rest_sec"]
    if start:
        round_cfg["start_condition"] = start

    stop = {}
    if raw.get("stop_sec") is not None:
        stop["duration_sec"] = raw["stop_sec"]
    if raw.get("stop_below") is not None:
        stop["temp_below"] = raw["stop_below"]
    if raw.get("stop_above") is not None:
        stop["temp_above"] = raw["stop_above"]
    if stop:
        round_cfg["stop_condition"] = stop

    if raw.get("anomaly_below") is not None:
        round_cfg["anomaly_below"] = raw["anomaly_below"]
    return round_cfg


def _structured_round(raw):
    """Accept an already structured round; explicit keys win over flat fields."""
    round_cfg = _flat_round(raw)
    for key in ("cam", "heat", "cool", "start_condition", "stop_condition",
                "anomaly_below"):
        if key in raw and raw[key] is not None:
            round_cfg[key] = raw[key]
    return round_cfg


def _expand(raw_rounds, num_rounds):
    if not num_rounds or len(raw_rounds) >= num_rounds:
        return raw_rounds
    rounds = list(raw_rounds)
    last = rounds[-1]
    while len(rounds) < num_rounds:
        rounds.append(dict(last))
    return rounds


def normalize_loop_plan(payload):
    """Return the executor-shaped plan from agent-facing loop parameters.

    Idempotent: a structured plan (heat/cool/start_condition) passes through
    unchanged, so older callers keep working.
    """
    raw_rounds = [dict(item) for item in (payload.get("rounds") or []) if isinstance(item, dict)]
    shared = {field: payload[field] for field in SHARED_FIELDS
              if payload.get(field) is not None}
    starts = {field: payload[field] for field in START_FIELDS
              if payload.get(field) is not None}
    for index, raw in enumerate(raw_rounds):
        for field, value in shared.items():
            if raw.get(field) is None:
                raw[field] = value
        if index >= 1:
            for field, value in starts.items():
                if raw.get(field) is None:
                    raw[field] = value

    count = payload.get("num_rounds")
    if count is None:
        count = payload.get("total_rounds")
    try:
        num_rounds = int(count) if count not in (None, "") else 0
    except (TypeError, ValueError):
        num_rounds = 0
    raw_rounds = _expand(raw_rounds, num_rounds)

    default_cam = payload.get("cam_id")
    if default_cam not in {f"cam{i}" for i in range(1, 7)}:
        default_cam = None
    for raw in raw_rounds:
        if not raw.get("cam") and default_cam:
            raw["cam"] = default_cam

    plan = {
        "plan_id": payload.get("plan_id"),
        "hardware": payload.get("hardware") or "vlm_only",
        "rounds": [_structured_round(raw) for raw in raw_rounds],
    }
    if default_cam:
        plan["cam_id"] = default_cam
    for key in ("sample_interval_sec", "probe_interval_sec", "channel",
                "voltage", "current", "end_at", "session_id"):
        if payload.get(key) is not None:
            plan[key] = payload[key]
    return plan


def validate_loop_plan(plan):
    """Structural problems the executor can spot before touching hardware."""
    errors = []
    rounds = plan.get("rounds") or []
    if not rounds:
        return ["Missing rounds array"]

    for i, c in enumerate(rounds):
        idx = i + 1
        heat = c.get("heat")
        cool = c.get("cool")
        stop = c.get("stop_condition")

        if (heat is not None) != (cool is not None):
            missing = "cool" if heat is not None else "heat"
            errors.append(f"Round {idx}: {missing} is missing (heat and cool must both be given)")

        for phase_name, phase in (("heat", heat), ("cool", cool)):
            if phase and phase.get("mode") == "temp" and phase.get("target") == 0:
                errors.append(
                    f"Round {idx}: {phase_name} is in temp mode but target=0 "
                    f"(probably time given as temperature). Use {phase_name}_sec=X "
                    f"seconds or {phase_name}_to=X degrees"
                )

        if (heat is not None or cool is not None) and stop and any(
                k in stop for k in ("temp_below", "temp_above", "duration_sec")):
            errors.append(
                f"Round {idx}: has heat/cool but also stop_condition (stop_* is "
                f"vlm-only). To wait for a temperature before starting, use "
                f"start_condition instead"
            )

        if heat is None and cool is None and not stop:
            errors.append(
                f"Round {idx}: no heat/cool and no stop_condition "
                f"(give stop_sec / stop_below / stop_above)"
            )

        if not c.get("cam"):
            errors.append(f"Round {idx}: no cam given (defaults to cam1; set cam to use another)")

    return errors
