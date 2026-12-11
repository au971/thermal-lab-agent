"""Durable records for autonomous-loop runs.

Loop runs are first-class experiment-run rows (``kind="autonomous_loop"``),
so the run list, the single-executor check, stop/wait and campaign provenance
all see them. Writes are best-effort: a database failure must never disturb
the physical loop.
"""

from datetime import datetime, timezone
from threading import RLock

from sqlalchemy import select

from automation.runs import events as run_events
from database import SessionLocal, begin_write
from models import ExperimentRunDB

_lock = RLock()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def start_loop_run(run_id, plan, campaign_id=None, candidate_id=None):
    created_at = _now()
    state = {
        "run_id": run_id,
        "batch_id": None,
        "status": "running",
        "phase": "starting",
        "kind": "autonomous_loop",
        "session_id": plan.get("session_id"),
        "parent_run_id": plan.get("parent_run_id"),
        "campaign_id": campaign_id,
        "candidate_id": candidate_id,
        "plan": plan,
        "latest": None,
        "outcome": None,
        "reason": None,
        "exit_reason": None,
        "output": {"state": "unknown", "voltage_v": None, "current_a": None,
                   "observed_at": None},
        "data_url": None,
        "cancel_requested": False,
        "attempts": [],
        "created_at": created_at,
        "updated_at": created_at,
        "approved_at": created_at,
    }
    with _lock, SessionLocal() as db:
        begin_write(db)
        row = db.get(ExperimentRunDB, run_id)
        if row is None:
            db.add(ExperimentRunDB(run_id=run_id, request_id=None, status="running",
                                   created_at=created_at, state=state))
            db.commit()
            return state
        # A campaign proposes the run first; approval reuses that row.
        current = row.state
        if current.get("status") != "running" or current.get("kind") != "autonomous_loop":
            current = {
                **current,
                "status": "running",
                "phase": "starting",
                "updated_at": _now(),
                "approved_at": current.get("approved_at") or _now(),
            }
            row.state = current
            row.status = "running"
            db.commit()
        return current


def update_loop_run(run_id, **updates):
    with _lock, SessionLocal() as db:
        begin_write(db)
        row = db.get(ExperimentRunDB, run_id)
        if row is None:
            return None
        state = {**row.state, **updates, "updated_at": _now()}
        row.state = state
        row.status = state.get("status", row.status)
        db.commit()
        return state


def record_event(run_id, event_type, detail=None):
    with _lock, SessionLocal() as db:
        begin_write(db)
        row = db.get(ExperimentRunDB, run_id)
        if row is None:
            return None
        event = run_events.record(row, event_type, detail)
        db.commit()
        return event


def attach_campaign(run_id, campaign_id):
    return update_loop_run(run_id, campaign_id=campaign_id)


def finish_loop_run(run_id, status, reason, outcome=None, exit_reason=None):
    return update_loop_run(
        run_id, status=status, phase="finished", reason=reason,
        outcome=outcome, exit_reason=exit_reason, cancel_requested=False,
    )


def loop_runs(limit=50):
    query = select(ExperimentRunDB).order_by(ExperimentRunDB.created_at.desc()).limit(limit)
    with SessionLocal() as db:
        return [row.state for row in db.scalars(query)
                if (row.state or {}).get("kind") == "autonomous_loop"]
