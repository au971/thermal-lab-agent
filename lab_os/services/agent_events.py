"""Durable backend -> agent event queue.

The backend never calls the agent service. It appends events to the
``agent_events`` table; the agent service long-polls
``GET /api/agent-events?after=<id>&wait=25&status=pending`` and reports a
heartbeat listing its live chat sessions.

Every event is durable and is delivered at least once:

- An event that belongs to a chat session is stored ``pending``. The agent
  service delivers it when it is up, reopening the session from disk if it is
  not loaded, and acks it only after the session's turn has run. An agent
  restart therefore never loses it.
- An event about a run or campaign the operator has taken over
  (``automation/operator_control.py``) goes to the inbox instead of waking
  the agent.
- An event without a session (safety trip, lease expiry, device offline) is
  routed to the session of the run or campaign it names (``run_id``,
  ``campaign_id``, or a lease owner ``run:<id>``). When none can be found it is
  stored in the ``inbox``: the web UI lists it, and the operator can route it to
  a session (it becomes ``pending``) or dismiss it.

``handled`` keeps its old meaning for the browser fallback: True when a fresh
consumer heartbeat lists the session as live, so the agent acts on it now.

``request`` publishes an event that expects an answer (``attempt_review``) and
blocks the calling worker thread until ``respond`` is called, the timeout
passes, or no consumer is alive (in which case it returns ``None`` at once).
"""

from __future__ import annotations

import threading
import time
from datetime import datetime

import database
from core import events as bus
from models import AgentEventDB

TOPIC = "agent_event"
HEARTBEAT_TTL_SEC = 10.0
# A pending event older than this is closed instead of waking the agent: the
# run or campaign it describes has long moved on.
STALE_AFTER_SEC = 6 * 3600
MAX_WAIT_SEC = 30.0
MAX_LIMIT = 200

PENDING = "pending"
ACKED = "acked"
DROPPED = "dropped"
INBOX = "inbox"
RESPONDED = "responded"
EXPIRED = "expired"
STATUSES = (PENDING, ACKED, DROPPED, INBOX, RESPONDED, EXPIRED)
ACK_STATUSES = (ACKED, DROPPED)

# Patched by tests; the production value is the app's session factory.
SessionLocal = database.SessionLocal

_lock = threading.RLock()
_changed = threading.Condition(_lock)
_version = 0
_consumers: dict[str, dict] = {}
_waiters: dict[int, threading.Event] = {}


class AgentEventNotFound(LookupError):
    pass


class AgentEventConflict(RuntimeError):
    pass


def _now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _to_dict(row):
    return {
        "id": row.id,
        "kind": row.kind,
        "session_id": row.session_id,
        "status": row.status,
        "handled": bool(row.handled),
        "expects_response": bool(row.expects_response),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "payload": row.payload or {},
        "response": row.response,
        "note": row.note,
    }


def _bump():
    global _version
    with _changed:
        _version += 1
        _changed.notify_all()


# ---------------------------------------------------------------- consumers

def heartbeat(consumer, sessions=()):
    name = str(consumer or "").strip()[:100]
    if not name:
        raise ValueError("consumer is required")
    live = frozenset(str(s) for s in (sessions or []) if s)
    with _lock:
        _consumers[name] = {"seen": time.monotonic(), "sessions": live}
    return {"ok": True, "ttl_sec": HEARTBEAT_TTL_SEC}


def consumers():
    now = time.monotonic()
    with _lock:
        return [
            {"consumer": name, "age_sec": round(now - info["seen"], 2),
             "alive": now - info["seen"] <= HEARTBEAT_TTL_SEC,
             "sessions": sorted(info["sessions"])}
            for name, info in _consumers.items()
        ]


def consumer_alive(session_id=None):
    """True when a consumer is fresh and, if given, has the session live."""
    now = time.monotonic()
    with _lock:
        for info in _consumers.values():
            if now - info["seen"] > HEARTBEAT_TTL_SEC:
                continue
            if session_id is None or session_id in info["sessions"]:
                return True
    return False


def reset_consumers():
    """Forget every consumer heartbeat (tests and shutdown)."""
    with _lock:
        _consumers.clear()


# ----------------------------------------------------------------- publish

def _session_of_run(db, run_id, depth=0):
    from models import CampaignDB, ExperimentRunDB  # noqa: PLC0415

    row = db.get(ExperimentRunDB, str(run_id))
    if row is None:
        return None, None
    state = row.state or {}
    plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
    campaign_id = state.get("campaign_id") or plan.get("campaign_id")
    session = state.get("session_id") or plan.get("session_id")
    if not session and campaign_id:
        campaign = db.get(CampaignDB, str(campaign_id))
        session = ((campaign.state or {}).get("session_id") if campaign else None)
    parent = state.get("parent_run_id") or plan.get("parent_run_id")
    if not session and parent and depth < 3:
        session, parent_campaign = _session_of_run(db, parent, depth + 1)
        campaign_id = campaign_id or parent_campaign
    return session, campaign_id


def _operator_controlled(db, run_id, campaign):
    """True when the operator has taken over the run or its campaign."""
    from models import ExperimentRunDB  # noqa: PLC0415

    if campaign is not None and (campaign.state or {}).get("operator_control"):
        return True
    if run_id:
        row = db.get(ExperimentRunDB, str(run_id))
        if row is not None and (row.state or {}).get("operator_control"):
            return True
    return False


def resolve_links(payload):
    """``{run_id, campaign_id, session_id}`` named by (or derivable from) a payload."""
    from models import CampaignDB  # noqa: PLC0415

    payload = payload if isinstance(payload, dict) else {}
    run_id = payload.get("run_id")
    owners = [str(payload.get("owner") or "")] + [str(o) for o in payload.get("owners") or []]
    owner = next((o for o in owners if o.startswith("run:")), "")
    if not run_id and owner.startswith("run:"):
        run_id = owner[4:]
    links = {"run_id": run_id or None, "campaign_id": payload.get("campaign_id") or None,
             "session_id": None}
    try:
        with SessionLocal() as db:
            if run_id:
                session, campaign_id = _session_of_run(db, run_id)
                links["session_id"] = session
                links["campaign_id"] = links["campaign_id"] or campaign_id
            campaign = db.get(CampaignDB, str(links["campaign_id"])) if links["campaign_id"] else None
            if not links["session_id"] and campaign is not None:
                links["session_id"] = (campaign.state or {}).get("session_id")
            if _operator_controlled(db, run_id, campaign):
                links["operator_control"] = True
    except Exception as exc:  # noqa: BLE001 - routing is best effort; the inbox catches the rest
        print(f"[Agent events] could not resolve links: {exc}")
    return links


def _insert(kind, payload, session_id, handled, expects_response, status=None):
    with SessionLocal() as db:
        database.begin_write(db)
        row = AgentEventDB(
            kind=str(kind)[:40],
            session_id=str(session_id)[:100] if session_id else None,
            status=status or PENDING,
            handled=1 if handled else 0,
            expects_response=1 if expects_response else 0,
            created_at=_now(),
            payload=dict(payload or {}),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _to_dict(row)


def publish(kind, payload, session_id=None):
    """Append one durable event; returns it with ``handled`` decided now.

    An event without a session is routed through its run/campaign links, else
    it goes to the inbox.
    """
    payload = dict(payload or {})
    links = resolve_links(payload)
    if session_id:
        links["session_id"] = str(session_id)
    controlled = bool(links.pop("operator_control", False))
    payload["links"] = links
    session_id = links["session_id"]
    # Under operator takeover the agent is not woken; the operator sees it in the inbox.
    status = PENDING if session_id and not controlled else INBOX
    handled = status == PENDING and consumer_alive(str(session_id))
    event = _insert(kind, payload, session_id, handled, expects_response=False, status=status)
    if controlled:
        _set_status(event["id"], INBOX, note="The operator has taken over; the agent was not woken.")
        event = get_event(event["id"])
    _bump()
    bus.publish(TOPIC, event)
    if status == INBOX:
        _announce_inbox()
    return event


def _announce_inbox():
    try:
        bus.broadcast_event("state_changed", {"domain": "agent_inbox"})
    except Exception:  # noqa: BLE001 - a UI event never blocks the publisher
        pass


def request(kind, payload, timeout, session_id=None):
    """Publish an event that expects ``respond``; returns the response or None."""
    if not consumer_alive():
        event = _insert(kind, payload, session_id, handled=False, expects_response=True,
                        status=EXPIRED)
        _set_status(event["id"], EXPIRED, note="No agent consumer was alive to answer.")
        _bump()
        return None
    waiter = threading.Event()
    with _lock:
        event = _insert(kind, payload, session_id, handled=True, expects_response=True)
        _waiters[event["id"]] = waiter
    _bump()
    bus.publish(TOPIC, event)
    waiter.wait(max(0.0, float(timeout)))
    with _lock:
        _waiters.pop(event["id"], None)
        # respond() sets the waiter under this lock, so this check is final.
        if not waiter.is_set():
            _set_status(event["id"], EXPIRED, note=f"No response within {float(timeout):.0f} s.",
                        only_from=(PENDING, ACKED))
            return None
    return get_event(event["id"]).get("response")


# --------------------------------------------------------------- consumers' API

def _set_status(event_id, status, *, note=None, response=None, only_from=None):
    with SessionLocal() as db:
        database.begin_write(db)
        row = db.get(AgentEventDB, int(event_id))
        if row is None:
            raise AgentEventNotFound(f"Agent event not found: {event_id}")
        if only_from and row.status not in only_from:
            raise AgentEventConflict(f"Agent event {event_id} is {row.status}.")
        row.status = status
        row.updated_at = _now()
        if note is not None:
            row.note = str(note)[:2000]
        if response is not None:
            row.response = response
        db.commit()
        db.refresh(row)
        return _to_dict(row)


def ack(event_id, status=ACKED, note=None):
    if status not in ACK_STATUSES:
        raise ValueError(f"status must be one of {list(ACK_STATUSES)}")
    event = _set_status(event_id, status, note=note, only_from=(PENDING,))
    _bump()
    return event


def respond(event_id, response):
    if not isinstance(response, dict):
        raise ValueError("response must be an object")
    with _lock:
        waiter = _waiters.get(int(event_id))
        if waiter is None:
            current = get_event(event_id)
            raise AgentEventConflict(
                f"Agent event {event_id} is not awaiting a response ({current['status']}).")
        event = _set_status(event_id, RESPONDED, response=response, only_from=(PENDING, ACKED))
        waiter.set()
    _bump()
    return event


def route(event_id, session_id):
    """Send an inbox (or dropped) event to a chat session; it becomes pending."""
    session_id = str(session_id or "").strip()[:100]
    if not session_id:
        raise ValueError("session_id is required")
    with SessionLocal() as db:
        row = db.get(AgentEventDB, int(event_id))
        if row is None:
            raise AgentEventNotFound(f"Agent event not found: {event_id}")
        if row.expects_response or row.status not in (INBOX, DROPPED):
            raise AgentEventConflict(f"Agent event {event_id} is {row.status}.")
        row.session_id = session_id
        row.status = PENDING
        row.handled = 1 if consumer_alive(session_id) else 0
        row.updated_at = _now()
        row.note = f"Routed to session {session_id} by the operator."
        payload = dict(row.payload or {})
        payload["links"] = {**(payload.get("links") or {}), "session_id": session_id}
        row.payload = payload
        db.commit()
        db.refresh(row)
        event = _to_dict(row)
    _bump()
    _announce_inbox()
    return event


def dismiss(event_id, note=None):
    """Close an inbox or pending event without delivering it."""
    event = _set_status(event_id, DROPPED, note=note or "Dismissed by the operator.",
                        only_from=(INBOX, PENDING))
    _bump()
    _announce_inbox()
    return event


def expire_orphaned_requests():
    """After a restart no worker waits for old requests; close them."""
    with SessionLocal() as db:
        rows = (db.query(AgentEventDB)
                .filter(AgentEventDB.expects_response == 1,
                        AgentEventDB.status.in_((PENDING, ACKED)))
                .all())
        for row in rows:
            row.status = EXPIRED
            row.updated_at = _now()
            row.note = "Backend restarted before a response arrived."
        db.commit()
        return len(rows)


# ------------------------------------------------------------------ queries

def get_event(event_id):
    with SessionLocal() as db:
        row = db.get(AgentEventDB, int(event_id))
        if row is None:
            raise AgentEventNotFound(f"Agent event not found: {event_id}")
        return _to_dict(row)


def list_events(after=0, status=None, session_id=None, kind=None, limit=50):
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {list(STATUSES)}")
    limit = max(1, min(int(limit or 50), MAX_LIMIT))
    with SessionLocal() as db:
        query = db.query(AgentEventDB).filter(AgentEventDB.id > int(after or 0))
        if status:
            query = query.filter(AgentEventDB.status == status)
        if session_id:
            query = query.filter(AgentEventDB.session_id == str(session_id))
        if kind:
            query = query.filter(AgentEventDB.kind == str(kind))
        return [_to_dict(row) for row in query.order_by(AgentEventDB.id).limit(limit).all()]


def expire_stale(max_age_sec=None):
    """Close pending events older than ``STALE_AFTER_SEC``; returns how many."""
    from datetime import timedelta  # noqa: PLC0415

    age = STALE_AFTER_SEC if max_age_sec is None else float(max_age_sec)
    cutoff = (datetime.now().astimezone() - timedelta(seconds=age)).isoformat(
        timespec="milliseconds")
    with SessionLocal() as db:
        rows = (db.query(AgentEventDB)
                .filter(AgentEventDB.status == PENDING, AgentEventDB.expects_response == 0,
                        AgentEventDB.created_at < cutoff)
                .all())
        for row in rows:
            row.status = EXPIRED
            row.updated_at = _now()
            row.note = f"Not delivered within {age / 3600:g} h; closed as stale."
        db.commit()
    if rows:
        _bump()
    return len(rows)


def wait_for_events(after=0, wait=0.0, **filters):
    """Long-poll: return matching events, waiting up to ``wait`` seconds for one."""
    if filters.get("status") == PENDING:
        expire_stale()
    deadline = time.monotonic() + max(0.0, min(float(wait or 0.0), MAX_WAIT_SEC))
    while True:
        with _lock:
            seen = _version
        found = list_events(after=after, **filters)
        remaining = deadline - time.monotonic()
        if found or remaining <= 0:
            return found
        with _changed:
            if _version == seen:
                _changed.wait(min(remaining, 1.0))
