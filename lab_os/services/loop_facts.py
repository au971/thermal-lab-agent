"""Per-round facts of a finished heat/cool loop, read from its telemetry.

Read-only and after the fact: the loop's orchestration, triggering, sampling
and disk writes are untouched (AGENTS.md safety invariant 5). Each round is
its own telemetry batch (``run_timestamp``); the supply is on only while the
round heats, so the powered samples mark the heat phase.

Facts only, no verdict: the agent judges them (without this it used
bash/awk on CSVs to get these numbers).
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

import database
from models import TelemetryDataDB

POWER_ON_A = 0.02      # below this the output counts as off
END_SLACK_SEC = 10     # the last sample may land just after the run's update


def _iso(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _num(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _round(value, digits=2):
    return None if value is None else round(value, digits)


def _column(cam_id):
    digits = "".join(ch for ch in str(cam_id or "") if ch.isdigit())
    index = int(digits) if digits else 1
    return f"t{index}" if 1 <= index <= 6 else "t1"


def _target(phase):
    if isinstance(phase, dict) and phase.get("mode") == "temp":
        return _num(phase.get("target"))
    return None


def _one_round(index, batch_id, rows, cfg):
    column = _column(cfg.get("cam"))
    samples = []
    for row in rows:
        temp = _num(getattr(row, column))
        elapsed = _num(row.elapsed_sec)
        if temp is None or elapsed is None:
            continue
        power = (_num(row.voltage) or 0.0) * (_num(row.current) or 0.0)
        samples.append((elapsed, temp, power, (_num(row.current) or 0.0) > POWER_ON_A))
    if not samples:
        return None
    peak = max(samples, key=lambda item: item[1])
    powered = [item for item in samples if item[3]]
    heat_target = _target(cfg.get("heat"))
    cool_target = _target(cfg.get("cool"))
    reached = next((item[0] for item in samples if heat_target is not None and item[1] >= heat_target), None)
    facts = {
        "round": index + 1,
        "batch_id": batch_id,
        "started_at": rows[0].created_at,
        "samples": len(samples),
        "start_temp_c": _round(samples[0][1]),
        "peak_temp_c": _round(peak[1]),
        "peak_at_sec": _round(peak[0], 1),
        "end_temp_c": _round(samples[-1][1]),
        "duration_sec": _round(samples[-1][0], 1),
        "heat_sec": _round(powered[-1][0], 1) if powered else None,
        "mean_heat_power_w": _round(sum(item[2] for item in powered) / len(powered)) if powered else None,
        "heat_target_c": heat_target,
        "heat_target_reached_at_sec": _round(reached, 1),
        "cool_target_c": cool_target,
    }
    return {key: value for key, value in facts.items() if value is not None}


def round_facts(state):
    """[{round, start/peak/end temperature, heat time and power, ...}] for a
    finished loop run state; [] when its telemetry cannot be found."""
    plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
    plan_id = plan.get("plan_id")
    start = _iso(state.get("created_at"))
    end = _iso(state.get("updated_at"))
    if not plan_id or start is None:
        return []
    query = (select(TelemetryDataDB)
             .where(TelemetryDataDB.plan_id == str(plan_id))
             .where(TelemetryDataDB.created_at >= start.isoformat(timespec="milliseconds")))
    if end is not None:
        limit = (end + timedelta(seconds=END_SLACK_SEC)).isoformat(timespec="milliseconds")
        query = query.where(TelemetryDataDB.created_at <= limit)
    with database.SessionLocal() as db:
        rows = list(db.scalars(query.order_by(TelemetryDataDB.run_timestamp, TelemetryDataDB.elapsed_sec)))
    batches = {}
    for row in rows:
        batches.setdefault(row.run_timestamp, []).append(row)
    rounds_cfg = plan.get("rounds") if isinstance(plan.get("rounds"), list) else []
    out = []
    for index, (batch_id, batch_rows) in enumerate(batches.items()):
        cfg = rounds_cfg[index] if index < len(rounds_cfg) and isinstance(rounds_cfg[index], dict) else {}
        facts = _one_round(index, batch_id, batch_rows, cfg)
        if facts:
            out.append(facts)
    return out
