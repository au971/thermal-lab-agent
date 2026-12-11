"""Operator takeover of a run or campaign.

``take_over`` pauses the run (at its next checkpoint) or campaign and marks it
``operator_control``. While the mark is set:

- the agent and MCP clients may not resume, continue, modify, skip or submit
  candidates for it (``guard`` raises; stopping stays allowed);
- events about it do not wake the agent: ``services.agent_events`` reads the
  same mark and puts them in the inbox instead.

``hand_back`` clears the mark and resumes it. Both steps are recorded in the
run's or campaign's event history.
"""

from __future__ import annotations

from datetime import datetime, timezone

import database
from automation.runs import events as run_events
from models import CampaignDB, ExperimentRunDB

AGENT_CLIENTS = frozenset({"agent", "mcp"})
KINDS = ("run", "campaign")


class OperatorControlled(RuntimeError):
    """The agent tried to steer something the operator has taken over."""


class NotFound(LookupError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _row(db, kind, owner_id):
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    model = CampaignDB if kind == "campaign" else ExperimentRunDB
    row = db.get(model, str(owner_id))
    if row is None:
        raise NotFound(f"{kind} not found: {owner_id}")
    return row


def status(kind, owner_id):
    """The operator-control mark (``{by, at}``) or None."""
    with database.SessionLocal() as db:
        return (_row(db, kind, owner_id).state or {}).get("operator_control")


def _mark(kind, owner_id, value, event_type, actor):
    with database.SessionLocal() as db:
        row = _row(db, kind, owner_id)
        state = dict(row.state or {})
        if value is None:
            state.pop("operator_control", None)
        else:
            state["operator_control"] = value
        state["updated_at"] = _now()
        row.state = state
        run_events.record(row, event_type, {"actor": actor}, db=db)
        db.commit()
        return state


def _announce(kind, owner_id):
    try:
        from core.events import broadcast_event  # noqa: PLC0415

        broadcast_event("state_changed", {"domain": "activity", "kind": kind, "id": owner_id})
    except Exception:  # noqa: BLE001 - a UI event never blocks the takeover
        pass


def take_over(kind, owner_id, actor="operator"):
    """Pause it and keep the agent's hands off until ``hand_back``."""
    if status(kind, owner_id):
        return {"kind": kind, "id": owner_id, "operator_control": status(kind, owner_id),
                "paused": False}
    paused = False
    if kind == "campaign":
        from automation import campaigns  # noqa: PLC0415

        try:
            campaigns.pause_campaign(owner_id, actor=actor)
            paused = True
        except Exception:  # noqa: BLE001 - not running: the mark still applies
            paused = False
    else:
        from automation import protocol_runs  # noqa: PLC0415

        paused = bool(protocol_runs.request_pause(owner_id))
    mark = {"by": actor, "at": _now()}
    _mark(kind, owner_id, mark, "operator_takeover", actor)
    _announce(kind, owner_id)
    return {"kind": kind, "id": owner_id, "operator_control": mark, "paused": paused}


def hand_back(kind, owner_id, actor="operator"):
    """Clear the mark and resume it."""
    if not status(kind, owner_id):
        return {"kind": kind, "id": owner_id, "operator_control": None, "resumed": False}
    _mark(kind, owner_id, None, "operator_handback", actor)
    resumed = False
    if kind == "campaign":
        from automation import campaigns  # noqa: PLC0415

        try:
            campaigns.resume_campaign(owner_id, actor=actor)
            resumed = True
        except Exception:  # noqa: BLE001 - not paused: nothing to resume
            resumed = False
    else:
        from automation import protocol_runs  # noqa: PLC0415

        resumed = bool(protocol_runs.request_resume(owner_id))
    _announce(kind, owner_id)
    return {"kind": kind, "id": owner_id, "operator_control": None, "resumed": resumed}


def guard(kind, owner_id, client, action=""):
    """Refuse an agent/MCP request on something under operator control."""
    if str(client or "") not in AGENT_CLIENTS or action == "stop":
        return
    try:
        mark = status(kind, owner_id)
    except NotFound:
        return
    if mark:
        raise OperatorControlled(
            f"The operator has taken over this {kind} ({mark.get('by')}, {mark.get('at')}); "
            "wait until it is handed back.")
