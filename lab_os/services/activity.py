"""The agent activity timeline: one time-ordered stream per run or campaign.

It merges three records that already exist:

- ``run_events``: what was done (created, approved, started, candidates,
  pause/stop, takeover, finished), for the campaign and every run under it;
- ``agent_events``: when and why the agent was woken (run finished, awaiting
  operator, campaign decision, safety trip, device offline) and what came of it;
- ``lab_notes``: the reasoning and conclusions (hypothesis, decision, failure).

Each item says what happened (``title``), why or with what result
(``summary``) and links to its run, campaign and chat session. Read-only;
nothing here imports the automation layer.

``view="compact"`` is what the Activity panel shows: a child run's start and
finish fold into its parent's, auto-notes and "science recorded" markers are
dropped, finished items carry the measured facts, and the facts a run
recorded become milestones on the time axis (target reached, peak). A
"run finished" wake-up the agent handled is dropped too: its report is in
the chat. Wake-ups that need a decision, and ones nobody handled, stay. The
raw view keeps every stored record.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

import database
from models import AgentEventDB, CampaignDB, ExperimentRunDB, LabNoteDB, RunEventDB

MAX_LIMIT = 1000
AGENT_EVENT_SCAN = 5000

RUN_TITLES = {
    "created": "Created",
    "proposed": "Proposed",
    "approved": "Approved",
    "started": "Started",
    "finished": "Finished",
    "completed": "Completed",
    "science": "Science recorded",
    "run_attached": "Run attached",
    "candidate_submitted": "Candidate submitted",
    "candidate_started": "Candidate started",
    "candidate_observed": "Candidate observed",
    "candidate_skipped": "Candidate skipped",
    "replan_requested": "Replan requested",
    "backend_restarted": "Backend restarted",
    "operator_takeover": "Operator took over",
    "operator_handback": "Handed back to the agent",
    "pause": "Paused",
    "resume": "Resumed",
    "stop": "Stopped",
    "approve": "Approved",
    "start": "Started",
    "agent_wait_timeout": "Paused: no agent decision",
    "time_budget_exhausted": "Time budget used up",
    "failed": "Failed",
}

AGENT_TITLES = {
    "finished": "Agent woken: run finished",
    "awaiting_operator": "Agent woken: decision needed",
    "campaign_decision": "Agent woken: next candidate",
    "attempt_review": "Agent asked to review an attempt",
    "safety_trip": "Safety trip",
    "lease_expired": "Device lease ended",
    "device_offline": "Device offline",
    "device_online": "Device back online",
}

AGENT_OUTCOMES = {
    "pending": "waiting for the agent",
    "acked": "agent handled it",
    "dropped": "not delivered",
    "inbox": "in the operator inbox",
    "responded": "agent answered",
    "expired": "expired",
}


class ActivityNotFound(LookupError):
    pass


def _utc(value):
    """Any stored ISO time as a sortable UTC string (naive values are UTC)."""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _text(value, limit=300):
    if value in (None, "", {}, []):
        return ""
    if isinstance(value, dict):
        value = ", ".join(f"{k}={v}" for k, v in value.items() if v not in (None, "", {}, []))
    elif isinstance(value, (list, tuple)):
        value = ", ".join(str(v) for v in value)
    value = str(value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


# ------------------------------------------------------------------ scope

def _children(db, parents):
    """Run ids whose parent_run_id is one of ``parents`` (transitively)."""
    found, frontier = set(), set(parents)
    rows = list(db.scalars(select(ExperimentRunDB)))
    while frontier:
        nxt = set()
        for row in rows:
            state = row.state or {}
            plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
            parent = state.get("parent_run_id") or plan.get("parent_run_id")
            if parent in frontier and row.run_id not in found:
                found.add(row.run_id)
                nxt.add(row.run_id)
        frontier = nxt
    return found


def _scope(db, campaign_id=None, run_id=None, task_id=None):
    """(campaign ids, run ids) the timeline covers."""
    if campaign_id:
        campaign = db.get(CampaignDB, str(campaign_id))
        if campaign is None:
            raise ActivityNotFound(f"campaign not found: {campaign_id}")
        runs = set()
        for row in db.scalars(select(ExperimentRunDB)):
            state = row.state or {}
            plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
            if (state.get("campaign_id") or plan.get("campaign_id")) == campaign.campaign_id:
                runs.add(row.run_id)
        for candidate in (campaign.state or {}).get("candidates") or []:
            if candidate.get("run_id"):
                runs.add(str(candidate["run_id"]))
        runs |= _children(db, runs)
        return {campaign.campaign_id}, runs
    if task_id:
        runs = set()
        for row in db.scalars(select(ExperimentRunDB)):
            state = row.state or {}
            plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
            if (state.get("task_id") or plan.get("task_id")) == str(task_id):
                runs.add(row.run_id)
        if not runs:
            raise ActivityNotFound(f"no runs for task: {task_id}")
        return set(), runs | _children(db, runs)
    if run_id:
        if db.get(ExperimentRunDB, str(run_id)) is None:
            raise ActivityNotFound(f"run not found: {run_id}")
        runs = {str(run_id)} | _children(db, {str(run_id)})
        return set(), runs
    return None, None  # everything


# ----------------------------------------------------------------- sources

def _run_info(db, run_ids):
    """What the compact view needs per run: name, parent, kind, facts."""
    info = {}
    if run_ids is None:
        rows = db.scalars(select(ExperimentRunDB))
    elif run_ids:
        rows = db.scalars(select(ExperimentRunDB).where(ExperimentRunDB.run_id.in_(run_ids)))
    else:
        rows = []
    for row in rows:
        state = row.state or {}
        plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
        science = state.get("science") if isinstance(state.get("science"), dict) else {}
        info[row.run_id] = {
            "name": plan.get("name") or state.get("name") or row.run_id,
            "parent": state.get("parent_run_id") or plan.get("parent_run_id"),
            "kind": state.get("kind") or plan.get("kind"),
            "status": state.get("status"),
            "created_at": state.get("created_at"),
            "observed": science.get("observed"),
            "outcome": state.get("outcome") if isinstance(state.get("outcome"), dict) else {},
            "task_title": plan.get("task_title"),
            "session_id": state.get("session_id") or plan.get("session_id"),
        }
    return info


def _run_event_items(db, campaigns, runs, names):
    query = select(RunEventDB)
    if campaigns is not None:
        clauses = []
        if campaigns:
            clauses.append((RunEventDB.owner_kind == "campaign") & RunEventDB.owner_id.in_(campaigns))
        if runs:
            clauses.append((RunEventDB.owner_kind == "run") & RunEventDB.owner_id.in_(runs))
        if not clauses:
            return []
        query = query.where(or_(*clauses))
    items = []
    for row in db.scalars(query):
        detail = row.detail or {}
        title = RUN_TITLES.get(row.type, row.type.replace("_", " ").capitalize())
        summary_parts = []
        if row.type == "candidate_submitted":
            summary_parts = [_text(detail.get("parameters")), _text(detail.get("note"))]
        elif row.type in ("finished", "completed"):
            summary_parts = [_text(detail.get("status")), _text(detail.get("reason"))]
        elif row.type == "science":
            summary_parts = ["fields: " + _text(detail.get("fields"))]
        else:
            summary_parts = [_text({k: v for k, v in detail.items() if k not in ("actor",)})]
        is_run = row.owner_kind == "run"
        items.append({
            "id": f"run_event:{row.id}",
            "at": _utc(row.at),
            "source": "run_event",
            "kind": row.type,
            "title": title,
            "summary": " · ".join(part for part in summary_parts if part),
            "actor": detail.get("actor"),
            "run_id": row.owner_id if is_run else (detail.get("run_id") or None),
            "run_name": names.get(row.owner_id) if is_run else None,
            "campaign_id": None if is_run else row.owner_id,
            "session_id": None,
            "detail": detail,
        })
    return items


def _agent_event_items(db, campaigns, runs):
    rows = db.scalars(select(AgentEventDB).order_by(AgentEventDB.id.desc()).limit(AGENT_EVENT_SCAN))
    items = []
    for row in rows:
        payload = row.payload or {}
        links = payload.get("links") or {}
        run_id = links.get("run_id") or payload.get("run_id")
        campaign_id = links.get("campaign_id") or payload.get("campaign_id")
        if campaigns is not None and not (
                (run_id and run_id in runs) or (campaign_id and campaign_id in campaigns)):
            continue
        sub = payload.get("event") if row.kind == "run_event" else row.kind
        title = AGENT_TITLES.get(sub or "", f"Agent event: {sub or row.kind}")
        why = payload.get("reason") or payload.get("message") or ""
        if row.kind == "safety_trip":
            why = f"{payload.get('cam_id')} read {payload.get('temp_c')} °C (limit {payload.get('limit_c')} °C)"
        elif row.kind in ("device_offline", "device_online"):
            why = str(payload.get("device_id") or "")
        outcome = AGENT_OUTCOMES.get(row.status, row.status)
        if row.note:
            outcome = f"{outcome}: {row.note}"
        items.append({
            "id": f"agent_event:{row.id}",
            "at": _utc(row.created_at),
            "source": "agent_event",
            "kind": sub or row.kind,
            "title": title,
            "summary": " · ".join(part for part in (_text(why), outcome) if part),
            "actor": "agent" if row.status in ("acked", "responded") else None,
            "run_id": run_id,
            "run_name": None,
            "campaign_id": campaign_id,
            "session_id": row.session_id,
            "status": row.status,
            "detail": {"payload": payload, "response": row.response, "note": row.note},
        })
    return items


def _note_items(db, campaigns, runs):
    query = select(LabNoteDB)
    if campaigns is not None:
        clauses = []
        if campaigns:
            clauses.append(LabNoteDB.campaign_id.in_(campaigns))
        if runs:
            clauses.append(LabNoteDB.run_id.in_(runs))
        if not clauses:
            return []
        query = query.where(or_(*clauses))
    items = []
    for row in db.scalars(query):
        reason = row.conclusion or row.observed or row.hypothesis or row.expected or ""
        if row.failure_reason:
            reason = f"{reason} · failed: {row.failure_reason}" if reason else f"failed: {row.failure_reason}"
        items.append({
            "id": f"note:{row.id}",
            "at": _utc(row.updated_at or row.created_at),
            "source": "note",
            "kind": "note",
            "title": f"Note: {row.title}" if row.title else "Lab note",
            "summary": _text(reason, 500),
            "actor": row.source,
            "run_id": row.run_id,
            "run_name": None,
            "campaign_id": row.campaign_id,
            "session_id": row.session_id,
            "detail": {"hypothesis": row.hypothesis, "expected": row.expected,
                       "observed": row.observed, "conclusion": row.conclusion,
                       "failure_reason": row.failure_reason, "confidence": row.confidence,
                       "tags": list(row.tags or [])},
        })
    return items


# ----------------------------------------------------------------- compact

MERGE_WINDOW_SEC = 5
GENERIC_REASONS = {"", "protocol completed.", "autonomous loop completed.",
                   "run completed.", "completed", "completed."}
FINISH_TITLES = {"succeeded": "Finished", "completed": "Finished", "failed": "Failed",
                 "interrupted": "Interrupted", "cancelled": "Stopped", "stopped": "Stopped",
                 "incomplete": "Incomplete"}
CHILD_LABELS = {"autonomous_loop": "heat/cool loop", "spec": "spec", "steady_state": "steady state",
                "target": "controller", "target_control": "controller"}


def _moment(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _num(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # NaN is no fact


def _fmt(value, unit=""):
    number = _num(value)
    if number is None:
        return ""
    text = f"{number:.1f}".rstrip("0").rstrip(".")
    return f"{text} {unit}".strip()


def _dur(seconds):
    seconds = _num(seconds)
    if seconds is None:
        return ""
    seconds = int(round(seconds))
    return f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"


def _observed(run):
    observed = run.get("observed")
    if isinstance(observed, dict):
        metrics = observed.get("metrics")
        return {**(metrics if isinstance(metrics, dict) else {}), **observed}
    return {}


def _facts_text(run):
    """The measured facts of a finished run, one short line."""
    m = _observed(run)
    parts = []
    final = m.get("final_temp_c", m.get("final_temp_raw"))
    if _num(final) is not None:
        parts.append(f"final {_fmt(final, '°C')}")
    if _num(m.get("hold_min_temp_c")) is not None and _num(m.get("hold_max_temp_c")) is not None:
        parts.append(f"hold {_fmt(m['hold_min_temp_c'])}–{_fmt(m['hold_max_temp_c'], '°C')}")
    if _num(m.get("rounds_done")) is not None:
        total = m.get("total_rounds")
        parts.append(f"{_fmt(m['rounds_done'])}/{_fmt(total)} rounds" if _num(total) is not None
                     else f"{_fmt(m['rounds_done'])} rounds")
    if _num(m.get("peak_power_w")) is not None:
        parts.append(f"peak power {_fmt(m['peak_power_w'], 'W')}")
    rounds = [item for item in m.get("rounds") or [] if isinstance(item, dict)]
    peaks = [_fmt(item.get("peak_temp_c")) for item in rounds if _num(item.get("peak_temp_c")) is not None]
    if peaks:
        parts.append(f"peaks {'/'.join(peaks)} °C")
    return " · ".join(parts)


def _milestones(info, items):
    """Target reached / peak as items at run start + recorded elapsed time."""
    started = {}
    for item in items:
        if item["source"] == "run_event" and item["kind"] == "started" and item["run_id"]:
            started.setdefault(item["run_id"], item["at"])
    out = []
    for run_id, run in info.items():
        m = _observed(run)
        base = _moment(started.get(run_id) or _utc(run.get("created_at")))
        if not m or base is None:
            continue

        def add(kind, sec, title, summary=""):
            out.append({
                "id": f"measurement:{run_id}:{kind}",
                "at": _utc((base + timedelta(seconds=float(sec))).isoformat()),
                "source": "measurement", "kind": kind, "title": title, "summary": summary,
                "actor": None, "run_id": run_id, "run_name": run["name"],
                "campaign_id": None, "session_id": None,
                "detail": {"elapsed_sec": float(sec)},
            })

        target = m.get("target_c")
        reached = _num(m.get("reached_at_sec", m.get("target_reached_at_sec")))
        if reached is not None:
            add("target_reached", reached,
                f"Reached {_fmt(target, '°C')}" if _num(target) is not None else "Reached the target",
                f"after {_dur(reached)}")
        peak = _num(m.get("peak_temp_c"))
        peak_at = _num(m.get("peak_at_sec", m.get("peak_elapsed_sec")))
        if peak is not None and peak_at is not None:
            over = _num(m.get("overshoot_c"))
            add("peak", peak_at, f"Peak {_fmt(peak, '°C')}",
                f"{_fmt(over, '°C')} over the target" if over is not None and over > 0 else "")
        for item in m.get("rounds") or []:
            if not isinstance(item, dict):
                continue
            started = _moment(_utc(item.get("started_at")))
            peak_at = _num(item.get("peak_at_sec"))
            if started is None or peak_at is None:
                continue
            heat_target = _num(item.get("heat_target_c"))
            parts = [f"from {_fmt(item.get('start_temp_c'), '°C')}"]
            if _num(item.get("heat_sec")) is not None:
                power = _fmt(item.get("mean_heat_power_w"), "W")
                parts.append(f"heated {_dur(item['heat_sec'])}" + (f" at {power}" if power else ""))
            if heat_target is not None:
                reached = _num(item.get("heat_target_reached_at_sec"))
                parts.append(f"{_fmt(heat_target, '°C')} reached at {_dur(reached)}" if reached is not None
                             else f"{_fmt(heat_target, '°C')} not reached")
            parts.append(f"ended {_fmt(item.get('end_temp_c'), '°C')}")
            moment = started + timedelta(seconds=peak_at)
            out.append({
                "id": f"measurement:{run_id}:round{item.get('round')}",
                "at": _utc(moment.isoformat()), "source": "measurement", "kind": "round_peak",
                "title": f"Round {item.get('round')}: peak {_fmt(item.get('peak_temp_c'), '°C')}",
                "summary": " · ".join(part for part in parts if part),
                "actor": None, "run_id": run_id, "run_name": run["name"],
                "campaign_id": None, "session_id": None, "detail": item,
            })
    return out


def _child_label(run, detail):
    label = CHILD_LABELS.get(run.get("kind") or "", run.get("kind") or "run")
    rounds = detail.get("rounds")
    return f"{label}, {rounds} rounds" if rounds else label


def _compact(items, info):
    """Fold duplicates and noise; see the module docstring."""
    by_key = {}
    for item in items:
        if item["source"] == "run_event" and item["kind"] in ("started", "finished") and item["run_id"]:
            by_key.setdefault((item["run_id"], item["kind"]), item)
    out = []
    folded = set()
    for item in items:
        run = info.get(item["run_id"] or "", {})
        if item["source"] == "run_event" and item["kind"] == "science":
            continue
        if item["source"] == "note" and item.get("actor") == "protocol":
            continue  # auto-note of the run's science record; its facts are shown
        if item["source"] == "agent_event" and item["kind"] == "finished" \
                and item.get("status") == "acked":
            continue  # the agent reported the run in the chat
        if item["source"] == "run_event" and item["kind"] in ("started", "finished"):
            parent = by_key.get((run.get("parent"), item["kind"]))
            if parent is not None:
                gap = abs((_moment(parent["at"]) - _moment(item["at"])).total_seconds()) \
                    if _moment(parent["at"]) and _moment(item["at"]) else None
                if gap is not None and gap <= MERGE_WINDOW_SEC:
                    parent.setdefault("merged", []).append({
                        "run_id": item["run_id"], "label": _child_label(run, item.get("detail") or {})})
                    folded.add(item["id"])
                    continue
        out.append(item)
    for item in out:
        run = info.get(item["run_id"] or "", {})
        merged = [part["label"] for part in item.get("merged", [])]
        if item["source"] == "run_event" and item["kind"] == "started":
            item["summary"] = " · ".join(merged)
        elif item["source"] == "run_event" and item["kind"] == "finished":
            detail = item.get("detail") or {}
            status = detail.get("status") or run.get("status")
            item["title"] = FINISH_TITLES.get(status, item["title"])
            reason = str(detail.get("reason") or "")
            facts = _facts_text(run)
            parts = [] if reason.strip().lower() in GENERIC_REASONS else [_text(reason)]
            if not facts:
                for child in item.get("merged", []):
                    facts = _facts_text(info.get(child["run_id"], {}))
                    if facts:
                        break
            item["summary"] = " · ".join(part for part in parts + [facts] if part)
    return out


# ------------------------------------------------------------------ public

# Same-millisecond tie order: what was done, what was measured, what was
# written down, then how the agent reacted.
SOURCE_RANK = {"run_event": 0, "measurement": 1, "note": 2, "agent_event": 3}


def _order(item):
    """Time, then source, then insertion order (ids are numeric per source)."""
    source, _, number = item["id"].partition(":")
    return item["at"], SOURCE_RANK.get(source, 9), int(number) if number.isdigit() else 0


def timeline(campaign_id=None, run_id=None, since=None, limit=300, task_id=None, view="raw"):
    """Oldest-first activity for a campaign (with its runs), a run (with its
    children), a user request (``task_id``: every run it started) or, with
    none, the whole lab; the newest ``limit`` items."""
    limit = max(1, min(int(limit or 300), MAX_LIMIT))
    since = _utc(since) if since else ""
    with database.SessionLocal() as db:
        campaigns, runs = _scope(db, campaign_id, run_id, task_id)
        info = _run_info(db, runs)
        names = {key: value["name"] for key, value in info.items()}
        items = (_run_event_items(db, campaigns, runs, names)
                 + _agent_event_items(db, campaigns, runs)
                 + _note_items(db, campaigns, runs))
        for item in items:
            if item["run_id"] and not item.get("run_name"):
                item["run_name"] = names.get(item["run_id"])
        scope = {"campaign_id": campaign_id, "run_id": run_id, "task_id": task_id,
                 "runs": sorted(runs) if runs is not None else None}
        if campaign_id:
            state = db.get(CampaignDB, str(campaign_id)).state or {}
            scope.update(name=state.get("name"), status=state.get("status"),
                         operator_control=state.get("operator_control"))
        elif run_id:
            state = db.get(ExperimentRunDB, str(run_id)).state or {}
            scope.update(name=names.get(str(run_id)), status=state.get("status"),
                         operator_control=state.get("operator_control"),
                         started_at=_utc(state.get("created_at")))
        elif task_id:
            roots = [value for key, value in info.items() if value["parent"] not in info]
            statuses = [value["status"] for value in roots]
            active = next((s for s in ("running", "paused", "queued", "awaiting_approval")
                           if s in statuses), None)
            scope.update(name=next((value["task_title"] for value in roots if value["task_title"]), task_id),
                         status=active or (statuses[-1] if statuses else None),
                         session_id=next((value["session_id"] for value in roots if value["session_id"]), None))
    items.sort(key=_order)
    if view == "compact":
        items = _compact(items, info) + _milestones(info, items)
        items.sort(key=_order)
    if since:
        items = [item for item in items if item["at"] >= since]
    return {"scope": scope, "items": items[-limit:], "total": len(items)}
