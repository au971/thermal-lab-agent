"""Run and campaign event history, stored in the append-only ``run_events`` table.

Events are not kept in the run/campaign ``state`` JSON, so a record's size does
not grow with its history. ``record`` adds an event in the caller's session,
so it commits (or rolls back) together with the state change it describes.
"""

from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import object_session

from models import CampaignDB, ExperimentRunDB, RunEventDB

RECENT = 20
MAX_PAGE = 500


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def owner_of(row):
    if isinstance(row, CampaignDB):
        return "campaign", row.campaign_id
    if isinstance(row, ExperimentRunDB):
        return "run", row.run_id
    raise TypeError(f"events belong to runs or campaigns, not {type(row).__name__}")


def record(row, event_type, detail=None, *, db=None, at=None):
    """Append one event for ``row`` (an ExperimentRunDB or CampaignDB)."""
    db = db or object_session(row)
    if db is None:
        raise ValueError("record() needs a row attached to a session or an explicit db")
    owner_kind, owner_id = owner_of(row)
    event = {"at": at or now(), "type": str(event_type), "detail": dict(detail or {})}
    db.add(RunEventDB(owner_kind=owner_kind, owner_id=owner_id, **event))
    return event


def _public(row):
    return {"id": row.id, "at": row.at, "type": row.type, "detail": row.detail or {}}


def recent(db, owner_kind, owner_id, limit=RECENT):
    """The newest ``limit`` events, oldest first."""
    rows = db.scalars(
        select(RunEventDB)
        .where(RunEventDB.owner_kind == owner_kind, RunEventDB.owner_id == owner_id)
        .order_by(RunEventDB.id.desc()).limit(max(0, int(limit))))
    return [_public(row) for row in reversed(list(rows))]


def history(db, owner_kind, owner_id, after=0, limit=200):
    """Events with id > ``after``, oldest first (cursor paging)."""
    rows = db.scalars(
        select(RunEventDB)
        .where(RunEventDB.owner_kind == owner_kind, RunEventDB.owner_id == owner_id,
               RunEventDB.id > int(after or 0))
        .order_by(RunEventDB.id).limit(max(1, min(int(limit), MAX_PAGE))))
    return [_public(row) for row in rows]


def all_events(db, owner_kind, owner_id):
    rows = db.scalars(
        select(RunEventDB)
        .where(RunEventDB.owner_kind == owner_kind, RunEventDB.owner_id == owner_id)
        .order_by(RunEventDB.id))
    return [_public(row) for row in rows]


def count(db, owner_kind, owner_id):
    return int(db.scalar(
        select(func.count()).select_from(RunEventDB)
        .where(RunEventDB.owner_kind == owner_kind, RunEventDB.owner_id == owner_id)) or 0)


def page(db, owner_kind, owner_id, after=0, limit=200):
    events = history(db, owner_kind, owner_id, after=after, limit=limit)
    return {"events": events, "cursor": events[-1]["id"] if events else int(after or 0),
            "total": count(db, owner_kind, owner_id)}


def delete_for(db, owner_kind, owner_id):
    """Remove an owner's history; only used when the owner itself is deleted."""
    db.execute(delete(RunEventDB).where(RunEventDB.owner_kind == owner_kind,
                                        RunEventDB.owner_id == owner_id))
