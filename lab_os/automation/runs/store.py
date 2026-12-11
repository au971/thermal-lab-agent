"""Shared run store primitives (database row access, no executor logic)."""

from datetime import datetime, timezone
from threading import RLock

from automation.runs import events as run_events
from database import begin_write
from models import ExperimentBatchDB, ExperimentRunDB

PENDING = {"awaiting_approval", "queued", "running"}
IN_FLIGHT = {"queued", "running"}
lock = RLock()


class RunNotFound(LookupError):
    pass


class RunConflict(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def output(state="unknown", voltage=None, current=None, observed_at=None):
    return {"state": state, "voltage_v": voltage, "current_a": current,
            "observed_at": observed_at}


def find(db, run_id):
    row = db.get(ExperimentRunDB, run_id)
    if row is None:
        batch = db.get(ExperimentBatchDB, run_id)
        row = db.get(ExperimentRunDB, batch.run_id) if batch else None
    if row is None:
        raise RunNotFound("Experiment run not found")
    return row


def change(row, event=None, **updates):
    """Apply ``updates``; ``event=(type, detail)`` goes to run_events in the same transaction."""
    if updates.get("status", row.status) in IN_FLIGHT and row.state.get("cancel_requested"):
        updates["phase"] = "stopping"
    state = {**row.state, **updates, "updated_at": now()}
    row.state = state
    row.status = state["status"]
    if event:
        run_events.record(row, *event)
    return state


def update(run_id, session_factory, event=None, **updates):
    with lock, session_factory() as db:
        begin_write(db)
        state = change(find(db, run_id), event=event, **updates)
        db.commit()
        return state


def newest(db, statuses=None):
    from sqlalchemy import select

    query = select(ExperimentRunDB)
    if statuses:
        query = query.where(ExperimentRunDB.status.in_(statuses))
    return db.scalar(query.order_by(ExperimentRunDB.created_at.desc()).limit(1))


def batch_id(db, data_dir):
    from pathlib import Path

    prefix = datetime.now().strftime("%Y%m%d_%H%M%S")
    batch = prefix
    suffix = 0
    while (db.get(ExperimentBatchDB, batch) or db.get(ExperimentRunDB, batch)
           or (Path(data_dir) / batch).exists()):
        suffix += 1
        batch = f"{prefix}_{suffix}"
    return batch
