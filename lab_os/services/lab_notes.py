"""Lab notebook: hypotheses, expectations, observations and conclusions.

Notes are written by the agent (``tool_notes``), by protocols (``lab.notes.add``)
and automatically when a protocol run that recorded ``lab.science()`` /
``lab.decide()`` finishes (one note per run, ``source="protocol"``). They are
searchable by keyword, tag, time range and linked run or campaign, so the agent
can check what was already tried before it designs the next experiment.
"""

from __future__ import annotations

from datetime import datetime, timezone

import database
from models import LabNoteDB, utc_now

SOURCES = ("agent", "protocol", "user")
TEXT_FIELDS = ("title", "hypothesis", "expected", "observed", "conclusion", "failure_reason")
MAX_TEXT = 4000
MAX_TAGS = 20
MAX_LIMIT = 200


class NoteNotFound(LookupError):
    pass


def _text(value, limit=MAX_TEXT):
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    return value[:limit] or None


def _tags(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",")
    tags = []
    for tag in value:
        tag = str(tag).strip().lower()[:40]
        if tag and tag not in tags:
            tags.append(tag)
    return tags[:MAX_TAGS]


def _confidence(value):
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("confidence must be a number between 0 and 1") from None
    if not 0.0 <= number <= 1.0:
        raise ValueError("confidence must be between 0 and 1")
    return number


def _moment(value, name):
    """Parse an ISO date/time; a naive value is taken as UTC."""
    if value in (None, ""):
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{name} must be an ISO date or date-time") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _to_dict(row):
    return {
        "id": row.id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "source": row.source,
        "title": row.title,
        "hypothesis": row.hypothesis,
        "expected": row.expected,
        "observed": row.observed,
        "conclusion": row.conclusion,
        "failure_reason": row.failure_reason,
        "confidence": row.confidence,
        "tags": list(row.tags or []),
        "run_id": row.run_id,
        "campaign_id": row.campaign_id,
        "session_id": row.session_id,
        "data": row.data,
    }


def _announce():
    try:
        from core.events import broadcast_event  # noqa: PLC0415

        broadcast_event("state_changed", {"domain": "notes"})
    except Exception:  # noqa: BLE001 - a UI event never blocks a write
        pass


def _apply(row, fields):
    for name in TEXT_FIELDS:
        if name in fields:
            setattr(row, name, _text(fields[name], 200 if name == "title" else MAX_TEXT))
    if "confidence" in fields:
        row.confidence = _confidence(fields["confidence"])
    if "tags" in fields:
        row.tags = _tags(fields["tags"])
    for name in ("run_id", "campaign_id", "session_id"):
        if name in fields:
            row_value = _text(fields[name], 100)
            setattr(row, name, row_value)
    if "data" in fields:
        data = fields["data"]
        if data is not None and not isinstance(data, dict):
            raise ValueError("data must be an object")
        row.data = data


def add(source="agent", **fields):
    """Create one note; at least one of the text fields must be filled."""
    if source not in SOURCES:
        raise ValueError(f"source must be one of {list(SOURCES)}")
    unknown = set(fields) - set(TEXT_FIELDS) - {
        "confidence", "tags", "run_id", "campaign_id", "session_id", "data"}
    if unknown:
        raise ValueError(f"unknown note fields: {sorted(unknown)}")
    if not any(_text(fields.get(name)) for name in TEXT_FIELDS):
        raise ValueError("a note needs at least one of: " + ", ".join(TEXT_FIELDS))
    with database.SessionLocal() as db:
        row = LabNoteDB(created_at=utc_now(), source=source, tags=[])
        _apply(row, fields)
        db.add(row)
        db.commit()
        db.refresh(row)
        note = _to_dict(row)
    _announce()
    return note


def get(note_id):
    with database.SessionLocal() as db:
        row = db.get(LabNoteDB, int(note_id))
        if row is None:
            raise NoteNotFound(f"Lab note not found: {note_id}")
        return _to_dict(row)


def delete(note_id):
    with database.SessionLocal() as db:
        row = db.get(LabNoteDB, int(note_id))
        if row is None:
            raise NoteNotFound(f"Lab note not found: {note_id}")
        db.delete(row)
        db.commit()
    _announce()
    return {"deleted": int(note_id)}


def search(q=None, tags=None, since=None, until=None, run_id=None, campaign_id=None,
           source=None, limit=20):
    """Newest first. ``q`` matches every word in any text field; ``tags`` must all match."""
    limit = max(1, min(int(limit or 20), MAX_LIMIT))
    since, until = _moment(since, "since"), _moment(until, "until")
    wanted_tags = _tags(tags)
    words = [w.lower() for w in str(q or "").split() if w.strip()]
    if source is not None and source not in SOURCES:
        raise ValueError(f"source must be one of {list(SOURCES)}")
    with database.SessionLocal() as db:
        query = db.query(LabNoteDB)
        if since:
            query = query.filter(LabNoteDB.created_at >= since)
        if until:
            query = query.filter(LabNoteDB.created_at <= until)
        if run_id:
            query = query.filter(LabNoteDB.run_id == str(run_id))
        if campaign_id:
            query = query.filter(LabNoteDB.campaign_id == str(campaign_id))
        if source:
            query = query.filter(LabNoteDB.source == source)
        for word in words:
            pattern = f"%{word}%"
            query = query.filter(
                LabNoteDB.title.ilike(pattern) | LabNoteDB.hypothesis.ilike(pattern)
                | LabNoteDB.expected.ilike(pattern) | LabNoteDB.observed.ilike(pattern)
                | LabNoteDB.conclusion.ilike(pattern) | LabNoteDB.failure_reason.ilike(pattern))
        rows = query.order_by(LabNoteDB.created_at.desc(), LabNoteDB.id.desc()).all()
        notes = []
        for row in rows:
            if wanted_tags and not set(wanted_tags) <= set(row.tags or []):
                continue
            notes.append(_to_dict(row))
            if len(notes) >= limit:
                break
        return notes


# ------------------------------------------------------- protocol run record

def _describe(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "; ".join(f"{key}: {val}" for key, val in value.items())
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value)
    return str(value)


def record_protocol_run(run_id, science, *, status=None, exit_reason=None, name=None,
                        campaign_id=None, session_id=None):
    """Write (or refresh) the note for a finished protocol run's science record.

    Nothing is written when the run recorded no science. The note is keyed by
    ``run_id`` with ``source="protocol"``, so a re-finalised run does not
    duplicate it.
    """
    science = science if isinstance(science, dict) else {}
    raw_decision = science.get("decision")
    decision = raw_decision if isinstance(raw_decision, dict) else None
    filled = {key: value for key, value in science.items() if value not in (None, "", {}, [])}
    if not filled:
        return None
    conclusion = None
    confidence = None
    if decision:
        conclusion = f"{decision.get('action', 'decided')}: {decision.get('reason', '')}".strip(": ")
        confidence = decision.get("confidence")
    elif raw_decision not in (None, ""):
        conclusion = _describe(raw_decision)
    if science.get("next"):
        nxt = f"next: {_describe(science.get('next'))}"
        conclusion = f"{conclusion}; {nxt}" if conclusion else nxt
    if science.get("notes"):
        conclusion = f"{conclusion} ({_describe(science['notes'])})" if conclusion else _describe(science["notes"])
    failed = status not in (None, "completed", "succeeded", "done")
    fields = {
        "title": name or f"Run {run_id}",
        "hypothesis": _describe(science.get("hypothesis") or science.get("question")),
        "expected": _describe(science.get("expected")),
        "observed": _describe(science.get("observed")),
        "conclusion": conclusion,
        "failure_reason": (exit_reason or status) if failed else None,
        "confidence": confidence if isinstance(confidence, (int, float))
        and 0 <= confidence <= 1 else None,
        "tags": ["protocol"] + (["failed"] if failed else []),
        "run_id": run_id,
        "campaign_id": campaign_id,
        "session_id": session_id,
        "data": {"science": science, "status": status, "exit_reason": exit_reason},
    }
    with database.SessionLocal() as db:
        row = (db.query(LabNoteDB)
               .filter(LabNoteDB.run_id == str(run_id), LabNoteDB.source == "protocol")
               .first())
        if row is None:
            row = LabNoteDB(created_at=utc_now(), source="protocol", tags=[])
            db.add(row)
        else:
            row.updated_at = utc_now()
        _apply(row, fields)
        db.commit()
        db.refresh(row)
        note = _to_dict(row)
    _announce()
    return note
