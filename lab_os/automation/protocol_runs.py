"""Durable records, launch and cancellation for agent-authored protocol runs.

A protocol is either started immediately (``start`` + ``launch``) or prepared
for operator approval (``prepare``; the generic approve endpoint then calls
``launch``).  Both paths write the same ``kind="protocol"`` run record, so the
run list, approval card, stop and recovery surfaces stay shared.
"""

import hashlib
import json
import re
import time
from datetime import datetime, timezone
import threading
from threading import Event, RLock, Thread

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from automation.protocol_capabilities import ProtocolCapabilityProvider
from automation.runs import events as run_events
from database import SessionLocal, begin_write
from lab_sdk import (
    LabSession, ProtocolBudgetExceeded, ProtocolCancelled, ProtocolError, run_protocol,
)
from models import ExperimentRunDB

PENDING = {"awaiting_approval", "queued", "running"}
_lock = RLock()
_cancel_events = {}
_controls = {}


class RunConflict(RuntimeError):
    pass


_ACTUATING = re.compile(
    r"lab\.(controlled_heat|run_loop|run_spec|run_steady_state|expose_laser)")


def is_read_only_source(source):
    """True when the protocol cannot energize anything."""
    return not _ACTUATING.search(str(source or ""))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_run_id():
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"protocol_{stamp}_{datetime.now().strftime('%f')[:3]}"


def register(run_id, variables=None):
    """Create the in-memory cancel/control handles once; later calls merge variables."""
    with _lock:
        event = _cancel_events.get(run_id)
        if event is None:
            event = Event()
            _cancel_events[run_id] = event
        control = _controls.setdefault(
            run_id, {"pause": Event(), "skip": Event(), "variables": {}})
        control["variables"].update(dict(variables or {}))
        return event


def event_for(run_id):
    with _lock:
        return _cancel_events.get(run_id)


def control_for(run_id):
    with _lock:
        return _controls.get(run_id)


def request_stop(run_id):
    with _lock:
        event = _cancel_events.get(run_id)
    if event is not None:
        event.set()
        _control_event(run_id, "stop", {})
        return True
    return False


def request_pause(run_id):
    control = control_for(run_id)
    if control is None:
        return False
    control["pause"].set()
    _control_event(run_id, "pause", {})
    return True


def request_resume(run_id):
    control = control_for(run_id)
    if control is None:
        return False
    control["pause"].clear()
    control["skip"].clear()
    _control_event(run_id, "resume", {})
    return True


def request_skip(run_id):
    control = control_for(run_id)
    if control is None:
        return False
    control["skip"].set()
    _control_event(run_id, "skip", {})
    return True


def request_modify(run_id, variables):
    control = control_for(run_id)
    if control is None:
        return False
    control["variables"].update(dict(variables or {}))
    _control_event(run_id, "modify", {"variables": dict(variables or {})})
    return True


def _control_event(run_id, action, detail):
    with _lock, SessionLocal() as db:
        begin_write(db)
        row = db.get(ExperimentRunDB, run_id)
        if row is None:
            return
        run_events.record(row, f"control_{action}", detail)
        row.state = {**row.state, "updated_at": _now()}
        db.commit()


def clear(run_id):
    with _lock:
        _cancel_events.pop(run_id, None)
        _controls.pop(run_id, None)


def _submission_hash(source, name, devices, safety, plan_id, variables,
                     task_id=None, skill=None, notify_session=True,
                     max_duration_sec=7200, auto_approve=True):
    payload = json.dumps({
        "source": source, "name": name, "devices": list(devices or []),
        "safety": dict(safety or {}), "plan_id": plan_id,
        "variables": dict(variables or {}),
        "task_id": task_id, "skill": skill,
        "notify_session": bool(notify_session),
        "max_duration_sec": int(max_duration_sec or 7200),
        "auto_approve": bool(auto_approve),
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _plan(name, source, devices, safety, plan_id, session_id, variables, skill,
          max_duration_sec, notify_session=True, task_id=None, submission_id=None,
          auto_approve=True, task_title=None):
    return {
        "kind": "protocol",
        "name": name or "Protocol",
        "devices": list(devices or []),
        "safety": dict(safety or {}),
        "plan_id": plan_id,
        "session_id": session_id,
        "skill": skill,
        "variables": dict(variables or {}),
        "source": source,
        "max_duration_sec": int(max_duration_sec or 7200),
        "notify_session": bool(notify_session),
        "task_id": str(task_id).strip()[:120] if task_id else None,
        "task_title": " ".join(str(task_title).split())[:200] if task_title else None,
        "submission_id": str(submission_id).strip()[:120] if submission_id else None,
        "submission_hash": (_submission_hash(
            source, name, devices, safety, plan_id, variables, task_id=task_id,
            skill=skill, notify_session=notify_session,
            max_duration_sec=max_duration_sec, auto_approve=auto_approve)
            if submission_id else None),
        "read_only": is_read_only_source(source),
    }


def _state(run_id, plan, status):
    created_at = _now()
    return {
        "run_id": run_id,
        "batch_id": None,
        "status": status,
        "phase": status,
        "kind": "protocol",
        "campaign_id": None,
        "candidate_id": None,
        "plan": plan,
        "latest": None,
        "outcome": None,
        "reason": None,
        "exit_reason": None,
        "observations": [],
        "science": {},
        "output": {"state": "unknown", "voltage_v": None, "current_a": None,
                   "observed_at": None},
        "data_url": None,
        "linked_runs": [],
        "cancel_requested": False,
        "attempts": [],
        "created_at": created_at,
        "updated_at": created_at,
        "approved_at": created_at if status == "running" else None,
    }


def _existing_submission(db, request_id, plan):
    existing = db.scalar(select(ExperimentRunDB).where(
        ExperimentRunDB.request_id == request_id))
    if existing is None:
        return None
    old_hash = ((existing.state or {}).get("plan") or {}).get("submission_hash")
    new_hash = (plan or {}).get("submission_hash")
    if old_hash and new_hash and old_hash != new_hash:
        raise RunConflict("submission_id was already used with different parameters")
    return existing


def _insert(state, request_id=None):
    with _lock, SessionLocal() as db:
        if request_id:
            existing = _existing_submission(db, request_id, state["plan"])
            if existing is not None:
                return existing.state, True
        # A concurrent retransmit may have inserted the same submission a
        # moment ago; give its commit a short window to become visible before
        # reporting a single-executor conflict.
        for attempt in range(20):
            pending = db.scalar(select(ExperimentRunDB).where(
                ExperimentRunDB.status.in_(PENDING)))
            if pending is None:
                break
            if request_id and attempt < 19:
                time.sleep(0.05)
                db.expire_all()
                existing = _existing_submission(db, request_id, state["plan"])
                if existing is not None:
                    return existing.state, True
                continue
            raise RunConflict("Another experiment is awaiting approval or running")
        row = ExperimentRunDB(run_id=state["run_id"], request_id=request_id,
                              status=state["status"],
                              created_at=state["created_at"], state=state)
        db.add(row)
        run_events.record(
            row, "proposed" if state["status"] == "awaiting_approval" else "started",
            {"devices": state["plan"]["devices"], "plan_id": state["plan"].get("plan_id")},
            at=state["created_at"])
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = _existing_submission(db, request_id, state["plan"])
            if existing is None:
                raise
            return existing.state, True
    return state, False


def prepare(run_id, name, source, devices, safety, plan_id=None, session_id=None,
            variables=None, skill=None, max_duration_sec=7200, notify_session=True,
            task_id=None, submission_id=None, task_title=None):
    """Record a protocol awaiting operator approval; nothing runs yet."""
    plan = _plan(name, source, devices, safety, plan_id, session_id,
                 variables, skill, max_duration_sec, notify_session, task_id,
                 submission_id, auto_approve=False, task_title=task_title)
    return _insert(_state(run_id, plan, "awaiting_approval"), submission_id)


def start(run_id, name, source, devices, safety, plan_id=None, session_id=None,
          variables=None, skill=None, max_duration_sec=7200, notify_session=True,
          task_id=None, submission_id=None, campaign_id=None, candidate_id=None,
          task_title=None):
    plan = _plan(name, source, devices, safety, plan_id, session_id,
                 variables, skill, max_duration_sec, notify_session, task_id,
                 submission_id, auto_approve=True, task_title=task_title)
    state = _state(run_id, plan, "running")
    if campaign_id:
        plan["campaign_id"] = state["campaign_id"] = campaign_id
        plan["candidate_id"] = state["candidate_id"] = candidate_id
    return _insert(state, submission_id)


def launch(run_id):
    """Start the executor thread for a recorded protocol (running or queued)."""
    with _lock, SessionLocal() as db:
        begin_write(db)
        row = db.get(ExperimentRunDB, run_id)
        if row is None or row.status not in PENDING:
            return False
        plan = dict((row.state or {}).get("plan") or {})
        if row.status != "running":
            state = {**(row.state or {}), "status": "running", "phase": "running",
                     "approved_at": (row.state or {}).get("approved_at") or _now(),
                     "updated_at": _now()}
            run_events.record(row, "approved", {})
            row.state = state
            row.status = "running"
            db.commit()
    register(run_id, plan.get("variables"))
    Thread(target=_execute, args=(run_id, plan), daemon=True,
           name=f"protocol-{run_id}").start()
    return True


def _hold_declared_devices(run_id, plan):
    """Lease the actuators a protocol declares; its child runs share them.

    The lease's heartbeat renews every lease of ``run:<run_id>``, including the
    ones capabilities take on demand, for as long as this worker thread lives.
    """
    from services import leases

    resources = leases.resources_from_declared(plan.get("devices"))
    lease = leases.Lease(resources, f"run:{run_id}", "protocol", note=plan.get("name"))
    return lease.watch(threading.current_thread())


def _end_hardware(run_id, provider, lease):
    """Safe-off what the protocol switched on, then drop all its leases."""
    from services import leases

    try:
        safe_end = getattr(provider, "safe_end", None)
        if safe_end is not None:
            safe_end()
    except Exception as exc:  # noqa: BLE001 - leases still get released
        print(f"[Protocol {run_id}] safe end failed: {exc}")
    finally:
        if lease is not None:
            lease.release()
        leases.release(f"run:{run_id}")


def _execute(run_id, plan):
    provider = ProtocolCapabilityProvider(
        devices=plan.get("devices"), safety=plan.get("safety"),
        cancel_event=event_for(run_id), run_id=run_id,
        campaign_id=plan.get("campaign_id"), session_id=plan.get("session_id"),
        max_seconds=plan.get("max_duration_sec") or 7200,
        plan_id=plan.get("plan_id"), control=control_for(run_id),
    )
    session = LabSession(provider)
    lease = None
    ended = False
    try:
        lease = _hold_declared_devices(run_id, plan)
        try:
            result = run_protocol(plan.get("source") or "", session,
                                  max_seconds=plan.get("max_duration_sec") or 7200)
        finally:
            # Hardware is safe before the run is reported finished.
            ended = True
            _end_hardware(run_id, provider, lease)
        event = event_for(run_id)
        stopped = bool(event is not None and event.is_set())
        _finish(
            run_id, "cancelled" if stopped else "succeeded",
            "Protocol stopped by the operator." if stopped else "Protocol completed.",
            plan, observations=result.get("observations"),
            science=result.get("science"),
            outcome={"provider": result.get("provider"),
                     "observations": len(result.get("observations") or []),
                     "runs": result.get("runs") or []},
            linked_runs=result.get("runs"),
            exit_reason="stopped" if stopped else "completed",
        )
    except ProtocolCancelled as exc:
        _finish(run_id, "cancelled", str(exc), plan, exit_reason="stopped",
                science=session.science_record, linked_runs=session.linked_runs)
    except (ProtocolError, ProtocolBudgetExceeded) as exc:
        _finish(run_id, "failed", str(exc), plan, exit_reason="error",
                science=session.science_record, linked_runs=session.linked_runs)
    except Exception as exc:  # noqa: BLE001 - a protocol failure must not kill the server
        _finish(run_id, "failed", f"{type(exc).__name__}: {exc}", plan,
                exit_reason="error", science=session.science_record,
                linked_runs=session.linked_runs)
    finally:
        if not ended:
            _end_hardware(run_id, provider, lease)
        clear(run_id)


def _finish(run_id, status, reason, plan, **kwargs):
    finish(run_id, status, reason, **kwargs)
    _record_note(run_id, status, plan, kwargs)
    if plan.get("read_only"):
        # A read-only helper has no hardware outcome to report; the caller is
        # usually already waiting for it and the wake would be pure noise.
        return
    if plan.get("notify_session") is False:
        # The caller (usually the agent) waits for this run itself.
        return
    science = kwargs.get("science")
    conclusion = science.get("decision") if isinstance(science, dict) else None
    payload = {
        "run_id": run_id, "kind": "protocol", "event": "finished",
        "status": status, "reason": reason, "needs_agent": True,
        "conclusion": conclusion,
    }
    from services.agent_notify import emit_run_event
    emit_run_event(plan.get("session_id"), payload)


def _record_note(run_id, status, plan, kwargs):
    """lab.science()/lab.decide() results become one lab note for the run."""
    try:
        from services import lab_notes  # noqa: PLC0415

        lab_notes.record_protocol_run(
            run_id, kwargs.get("science"), status=status, exit_reason=kwargs.get("exit_reason"),
            name=plan.get("name"), campaign_id=plan.get("campaign_id"),
            session_id=plan.get("session_id"))
    except Exception as exc:  # noqa: BLE001 - the run result is already saved
        print(f"[Protocol] could not record the lab note for {run_id}: {exc}")


def update(run_id, **updates):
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


def finish(run_id, status, reason, observations=None, outcome=None,
           exit_reason=None, science=None, linked_runs=None):
    with _lock, SessionLocal() as db:
        begin_write(db)
        row = db.get(ExperimentRunDB, run_id)
        if row is None:
            return None
        run_events.record(row, "finished", {
            "status": status, "reason": reason, "exit_reason": exit_reason,
        })
        state = {**row.state, "status": status, "phase": "finished",
                 "reason": reason, "observations": list(observations or []),
                 "science": dict(science or row.state.get("science") or {}),
                 "outcome": outcome, "exit_reason": exit_reason,
                 "linked_runs": list(linked_runs or row.state.get("linked_runs") or []),
                 "cancel_requested": False,
                 "updated_at": _now()}
        row.state = state
        row.status = status
        db.commit()
        return state
