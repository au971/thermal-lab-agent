"""Campaign design, durable state and candidate ledger.

A campaign is the layer above a single experiment run: an objective,
variables, constraints, budget and the candidates the agent submits.
This module owns the state machine and persistence only.  It never starts a
controller or touches hardware; ``campaign_runner`` runs the submitted
candidates through the experiment-run executor.
"""

import io
import json
import math
import time
import zipfile
from datetime import datetime, timezone
from threading import RLock

from sqlalchemy import select

from automation import candidates as candidate_lib
from automation.runs import events as run_events
from database import SessionLocal
from models import CampaignDB


STATUSES = {"draft", "approved", "running", "paused", "completed", "stopped", "failed"}
FINAL_STATUSES = {"completed", "stopped", "failed"}
EDITABLE_STATUSES = {"draft"}
SUBMIT_STATUSES = {"draft", "approved", "running", "paused"}
OBSERVE_STATUSES = {"proposed", "queued", "running"}

# Numeric metrics a thermal_spec run can report. Constraints and objectives
# naming anything else would silently be "missing" at observation time, so the
# manifest is rejected at creation instead.
KNOWN_METRICS = frozenset({
    "sample_count", "final_temp_c", "hold_end_temp_c", "max_temp_c", "min_temp_c",
    "mean_power_w", "peak_power_w", "duration_sec",
    "baseline_temp_c", "controller_peak_temp_c", "peak_measured_power_w",
    "probe_resistance_ohm", "hold_max_deviation_c", "hold_mean_deviation_c",
    "hold_std_c", "hold_temp_std_c", "hold_stability", "hold_stability_score",
    "max_error_c", "hold_sample_count",
})
VARIABLE_TYPES = {"float", "int", "categorical"}

_lock = RLock()


class CampaignNotFound(LookupError):
    pass


class CampaignConflict(RuntimeError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _finite(value, field):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    return float(value)


def _positive_int(value, field, maximum=100000):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{field} must be an integer between 1 and {maximum}")
    return value


def _require_known_metric(name, kind="metric"):
    metric = str(name or "").strip()
    if metric in KNOWN_METRICS or (metric.startswith("actual_") and metric.endswith("_sec")):
        return metric
    known = ", ".join(sorted(KNOWN_METRICS))
    raise ValueError(
        f"Unknown {kind} '{metric}'. Known metrics: {known}. "
        "The objective must be a measured metric; to minimize a control "
        "variable use its measured result (for power: peak_power_w or mean_power_w)."
    )


def normalize_manifest(raw):
    """Validate and normalize the campaign design document."""
    if not isinstance(raw, dict):
        raise ValueError("manifest must be an object")

    objective = raw.get("objective")
    if not isinstance(objective, dict):
        raise ValueError("manifest.objective is required")
    raw_terms = objective.get("terms")
    if raw_terms is not None:
        if not isinstance(raw_terms, list) or not raw_terms:
            raise ValueError("manifest.objective.terms must be a non-empty list")
        terms = []
        for term in raw_terms:
            if not isinstance(term, dict):
                raise ValueError("Each objective term must be an object")
            term_metric = str(term.get("metric") or "").strip()
            if not term_metric:
                raise ValueError("Each objective term needs a metric")
            term_metric = _require_known_metric(term_metric, "objective metric")
            term_direction = term.get("direction", "maximize")
            if term_direction not in ("maximize", "minimize"):
                raise ValueError("Objective term direction must be maximize or minimize")
            weight = _finite(term.get("weight", 1), "objective term weight")
            if weight == 0:
                raise ValueError("Objective term weight cannot be zero")
            terms.append({"metric": term_metric, "direction": term_direction, "weight": weight})
        target_value = objective.get("target_value")
        if target_value is not None:
            target_value = _finite(target_value, "objective.target_value")
        normalized_objective = {
            "metric": "scalarized",
            "direction": "minimize" if target_value is not None else "maximize",
            "terms": terms, "target_value": target_value,
        }
    else:
        metric = str(objective.get("metric") or "").strip()
        if not metric:
            raise ValueError("manifest.objective.metric (or terms) is required")
        metric = _require_known_metric(metric, "objective metric")
        direction = objective.get("direction", "maximize")
        if direction not in ("maximize", "minimize"):
            raise ValueError("manifest.objective.direction must be maximize or minimize")
        target_value = objective.get("target_value")
        if target_value is not None:
            target_value = _finite(target_value, "objective.target_value")
            # A target objective ranks by distance, so closer is always better.
            direction = "minimize"
        normalized_objective = {"metric": metric, "direction": direction,
                                "target_value": target_value}

    raw_variables = raw.get("variables")
    if not isinstance(raw_variables, list) or not raw_variables:
        raise ValueError("manifest.variables must be a non-empty list")
    variables = []
    names = set()
    for item in raw_variables:
        if not isinstance(item, dict):
            raise ValueError("Each variable must be an object")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ValueError("Each variable needs a name")
        if name in names:
            raise ValueError(f"Duplicate variable '{name}'")
        names.add(name)
        kind = item.get("type", "float")
        if kind == "integer":
            kind = "int"
        if kind not in VARIABLE_TYPES:
            raise ValueError(f"Variable '{name}' has unsupported type '{kind}'")
        variable = {"name": name, "type": kind, "unit": item.get("unit")}
        if kind == "categorical":
            values = item.get("values")
            if not isinstance(values, list) or not values:
                raise ValueError(f"Categorical variable '{name}' needs a non-empty values list")
            if len({candidate_lib.canonical_params({"v": v}) for v in values}) != len(values):
                raise ValueError(f"Categorical variable '{name}' has duplicate values")
            variable["values"] = values
        else:
            variable["lower"] = _finite(item.get("lower"), f"Variable '{name}' lower")
            variable["upper"] = _finite(item.get("upper"), f"Variable '{name}' upper")
            if variable["lower"] >= variable["upper"]:
                raise ValueError(f"Variable '{name}' needs lower < upper")
            if kind == "int":
                variable["lower"] = math.ceil(variable["lower"])
                variable["upper"] = math.floor(variable["upper"])
                if variable["lower"] > variable["upper"]:
                    raise ValueError(f"Variable '{name}' has no integer inside its bounds")
        variables.append(variable)

    budget = raw.get("budget") or {}
    if not isinstance(budget, dict):
        raise ValueError("manifest.budget must be an object")
    max_runs = _positive_int(int(budget.get("max_runs", 20)), "budget.max_runs", 100000)
    normalized_budget = {"max_runs": max_runs}
    normalized_budget["max_infeasible"] = _positive_int(
        int(budget.get("max_infeasible", max(20, max_runs * 10))),
        "budget.max_infeasible", 10000,
    )
    if budget.get("max_total_sec") is not None:
        normalized_budget["max_total_sec"] = _finite(budget["max_total_sec"], "budget.max_total_sec")
        if normalized_budget["max_total_sec"] <= 0:
            raise ValueError("budget.max_total_sec must be positive")

    # The agent picks every candidate; there is no built-in optimizer.
    if raw.get("optimizer") is not None:
        raise ValueError("manifest.optimizer is not supported: the agent submits every candidate")

    stopping = raw.get("stopping") or {}
    if not isinstance(stopping, dict):
        raise ValueError("manifest.stopping must be an object")
    normalized_stopping = {}
    if stopping.get("target_value") is not None:
        normalized_stopping["target_value"] = _finite(stopping["target_value"], "stopping.target_value")
    if stopping.get("max_runs_without_improvement") is not None:
        normalized_stopping["max_runs_without_improvement"] = _positive_int(
            int(stopping["max_runs_without_improvement"]), "stopping.max_runs_without_improvement", 10000
        )

    constraints = raw.get("constraints") or []
    if not isinstance(constraints, list) or any(not isinstance(c, dict) for c in constraints):
        raise ValueError("manifest.constraints must be a list of objects")
    for constraint in constraints:
        if "variable" in constraint and constraint.get("op") not in candidate_lib.CONSTRAINT_OPS:
            raise ValueError("Variable constraints need a supported op")
        if "metric" in constraint:
            if constraint.get("op") not in candidate_lib.CONSTRAINT_OPS:
                raise ValueError("Metric constraints need a supported op")
            _require_known_metric(constraint["metric"], "constraint metric")

    template = raw.get("template") or {"kind": "thermal_spec"}
    if not isinstance(template, dict) or not str(template.get("kind") or "").strip():
        raise ValueError("manifest.template.kind is required")
    from automation import processes  # lazy: keeps the registry out of the state machine
    template_kind = str(template.get("kind") or "thermal_spec")
    if processes.get(template_kind) is None:
        raise ValueError(
            f"Unsupported campaign template '{template_kind}'; use thermal_spec")
    if template_kind == "thermal_spec" and not str(template.get("plan_id") or "").strip():
        raise ValueError(
            "manifest.template.plan_id is required so the run can be charted")

    autonomy = raw.get("autonomy") or {"approval": "campaign"}
    if not isinstance(autonomy, dict) or autonomy.get("approval", "campaign") != "campaign":
        raise ValueError("manifest.autonomy.approval must be campaign; runs are never approved individually")
    # The agent picks every candidate and replans a dead search itself.
    for key in ("next_candidate", "replan"):
        if str(autonomy.get(key) or "agent").strip().lower() != "agent":
            raise ValueError(f"manifest.autonomy.{key} must be agent (the only mode)")
    agent_wait_timeout_sec = _finite(
        autonomy.get("agent_wait_timeout_sec", 1800),
        "autonomy.agent_wait_timeout_sec",
    )
    if not 0 < agent_wait_timeout_sec <= 86400:
        raise ValueError("manifest.autonomy.agent_wait_timeout_sec must be between 0 and 86400")

    return {
        "objective": normalized_objective,
        "variables": variables,
        "constraints": constraints,
        "budget": normalized_budget,
        "stopping": normalized_stopping,
        "template": template,
        "autonomy": {
            "approval": "campaign", "agent_wait_timeout_sec": agent_wait_timeout_sec,
        },
    }


def _find(db, campaign_id):
    row = db.get(CampaignDB, campaign_id)
    if row is None:
        raise CampaignNotFound("Campaign not found")
    return row


def _change(row, event=None, **updates):
    """Apply ``updates`` to the campaign state; ``event=(type, detail)`` is
    appended to run_events in the same transaction."""
    state = {**row.state, **updates, "updated_at": _now()}
    row.state = state
    row.status = state["status"]
    if event:
        run_events.record(row, *event)
    return state


def _require(row, allowed, action):
    if row.status not in allowed:
        raise CampaignConflict(f"Cannot {action} a campaign in status '{row.status}'")


def _new_campaign_id(db):
    prefix = "campaign_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    campaign_id = prefix
    suffix = 0
    while db.get(CampaignDB, campaign_id):
        suffix += 1
        campaign_id = f"{prefix}_{suffix}"
    return campaign_id


def create_campaign(name, manifest, description=None, parent_campaign_id=None, campaign_id=None, actor="api", session_id=None):
    name = str(name or "").strip()
    if not name:
        raise ValueError("Campaign name is required")
    normalized = normalize_manifest(manifest)
    with _lock, SessionLocal() as db:
        if parent_campaign_id:
            _find(db, parent_campaign_id)
        cid = campaign_id or _new_campaign_id(db)
        if db.get(CampaignDB, cid):
            raise CampaignConflict(f"Campaign '{cid}' already exists")
        created_at = _now()
        state = {
            "campaign_id": cid,
            "name": name,
            "description": str(description or "").strip() or None,
            "parent_campaign_id": parent_campaign_id,
            "session_id": session_id,
            "status": "draft",
            "manifest": normalized,
            "candidates": [],
            "counters": {"runs_started": 0, "runs_completed": 0, "runs_failed": 0},
            "runs_since_improvement": 0,
            "best": None,
            "created_at": created_at,
            "updated_at": created_at,
            "approved_at": None,
            "started_at": None,
            "finished_at": None,
            "elapsed_sec": 0.0,
            "running_since": None,
        }
        row = CampaignDB(campaign_id=cid, status="draft", created_at=created_at, state=state)
        db.add(row)
        run_events.record(row, "created", {"name": name, "actor": actor}, at=created_at)
        db.commit()
        return state


def create_manual_campaign(name, run_id, plan_id=None, cam_id=None, source="experiment_run"):
    """Create a draft campaign container for one direct experiment run.

    Direct runs remain executable through their existing tool, but their
    provenance is campaign-shaped: one candidate, one run, one report/audit.
    The scheduler skips manual campaigns.
    """
    with _lock, SessionLocal() as db:
        cid = _new_campaign_id(db)
        now = _now()
        manifest = {
            "objective": {"metric": "run_completed", "direction": "maximize", "target_value": None},
            "variables": [],
            "constraints": [],
            "budget": {"max_runs": 1},
            "stopping": {},
            "template": {"kind": "thermal_spec", "plan_id": plan_id, "cam_id": cam_id},
            "autonomy": {"approval": "campaign"},
        }
        candidate = {
            "candidate_id": "c0001", "parameters": {}, "source": "manual",
            "status": "queued", "predicted": None, "observation": None,
            "run_id": run_id, "created_at": now, "updated_at": now,
        }
        state = {
            "campaign_id": cid,
            "name": name or "Manual experiment",
            "description": f"Direct {source} run; campaign container for provenance.",
            "status": "draft",
            "manual": True,
            "source": source,
            "manifest": manifest,
            "candidates": [candidate],
            "counters": {"runs_started": 0, "runs_completed": 0, "runs_failed": 0},
            "runs_since_improvement": 0,
            "best": None,
            "created_at": now, "updated_at": now,
            "approved_at": None, "started_at": None, "finished_at": None,
            "elapsed_sec": 0.0, "running_since": None,
        }
        row = CampaignDB(campaign_id=cid, status="draft", created_at=now, state=state)
        db.add(row)
        run_events.record(row, "created", {"source": source, "run_id": run_id}, at=now)
        db.commit()
        return cid


def attach_manual_run(campaign_id, run_id):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        if not row.state.get("manual"):
            return row.state
        candidates = [dict(candidate) for candidate in row.state.get("candidates") or []]
        if not candidates:
            return row.state
        if not candidates[0].get("run_id"):
            candidates[0]["run_id"] = run_id
            candidates[0]["updated_at"] = _now()
        counters = {**row.state.get("counters", {})}
        counters["runs_started"] = max(1, int(counters.get("runs_started", 0)))
        state = _change(row, candidates=candidates, counters=counters,
                        event=("run_attached", {"run_id": run_id}))
        db.commit()
        return state


def mark_manual_running(campaign_id):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        if not row.state.get("manual") or row.status != "draft":
            return row.state
        candidates = [dict(candidate) for candidate in row.state.get("candidates") or []]
        for candidate in candidates:
            if candidate.get("status") == "queued":
                candidate["status"] = "running"
                candidate["updated_at"] = _now()
        counters = {**row.state.get("counters", {})}
        counters["runs_started"] = max(1, int(counters.get("runs_started", 0)))
        state = _change(row, status="running", started_at=_now(),
                        candidates=candidates, counters=counters,
                        event=("started", {"source": row.state.get("source")}))
        db.commit()
        return state


def close_manual_campaign(campaign_id, status="completed", reason=None):
    """Close a manual provenance container that has no run metrics (autonomous loop)."""
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        state = row.state
        if not state.get("manual") or row.status in FINAL_STATUSES:
            return state
        status = status if status in FINAL_STATUSES else "stopped"
        state = _change(
            row, status=status, finished_at=_now(),
            completion_reason=str(reason or status)[:500],
            event=("completed", {"status": status, "reason": reason}),
        )
        db.commit()
        return state


def _manual_metrics(summary, outcome, run_status=None):
    metrics = dict((outcome or {}).get("metrics") or {})
    metrics.setdefault("run_completed", 1.0 if run_status in ("succeeded", "incomplete") else 0.0)
    summary = summary or {}
    for source, target in (("final_temp_raw", "final_temp_c"), ("final_temp", "final_temp_c"),
                           ("max_temp_raw", "max_temp_c"), ("max_temp", "max_temp_c"),
                           ("peak_power_w", "peak_power_w"), ("max_error", "max_error_c")):
        value = summary.get(source)
        if type(value) in (int, float) and math.isfinite(value):
            metrics.setdefault(target, float(value))
    return metrics


def finish_manual_run(campaign_id, run_id, run_status, summary=None, outcome=None, reason=None):
    """Close the manual campaign after its run reaches a terminal state."""
    state = get_campaign(campaign_id)
    if not state.get("manual"):
        return state
    if state["status"] in FINAL_STATUSES:
        return state
    if state["status"] == "draft":
        mark_manual_running(campaign_id)
        state = get_campaign(campaign_id)
    metrics = _manual_metrics(summary, outcome, run_status)
    observed = any(key != "run_completed" for key in metrics)
    valid = run_status in ("succeeded", "incomplete") and observed
    failure_class = None if run_status == "succeeded" else run_status
    try:
        observe_candidate(
            campaign_id, "c0001", metrics, valid=valid, run_id=run_id,
            failure_class=failure_class, run_status=run_status,
        )
    except Exception as exc:
        print(f"[Campaign {campaign_id}] Could not close manual run {run_id}: {exc}")
        metrics = {}
        valid = False
        failure_class = failure_class or "observation_failed"
    if run_status in ("cancelled", "interrupted"):
        try:
            return stop_campaign(campaign_id)
        except CampaignConflict:
            return get_campaign(campaign_id)
    if valid:
        try:
            return complete_campaign(campaign_id, reason or "Manual run completed.")
        except CampaignConflict:
            return get_campaign(campaign_id)
    try:
        return fail_campaign(campaign_id, reason or f"Manual run ended as {run_status}.")
    except CampaignConflict:
        return get_campaign(campaign_id)


def get_campaign(campaign_id):
    """Campaign state plus its most recent events (full history: campaign_events)."""
    with SessionLocal() as db:
        row = _find(db, campaign_id)
        return {**row.state, "events": run_events.recent(db, "campaign", campaign_id)}


def campaign_events(campaign_id, after=0, limit=200):
    with SessionLocal() as db:
        _find(db, campaign_id)
        return run_events.page(db, "campaign", campaign_id, after=after, limit=limit)


def list_campaigns(status=None, limit=50):
    if status is not None and status not in STATUSES:
        raise ValueError(f"Unknown campaign status '{status}'")
    query = select(CampaignDB)
    if status:
        query = query.where(CampaignDB.status == status)
    with SessionLocal() as db:
        rows = db.scalars(query.order_by(CampaignDB.created_at.desc()).limit(max(1, min(limit, 200))))
        return [{k: row.state.get(k) for k in
                 ("campaign_id", "name", "status", "created_at", "updated_at", "best")}
                | {"candidate_count": len(row.state.get("candidates") or []),
                   "manual": bool(row.state.get("manual")),
                   "objective_metric": row.state["manifest"]["objective"].get("metric"),
                   "budget": row.state["manifest"]["budget"]}
                for row in rows]


def update_campaign(campaign_id, name=None, description=None, manifest=None):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        _require(row, EDITABLE_STATUSES, "edit")
        updates = {}
        if name is not None:
            name = str(name).strip()
            if not name:
                raise ValueError("Campaign name cannot be empty")
            updates["name"] = name
        if description is not None:
            updates["description"] = str(description).strip() or None
        if manifest is not None:
            updates["manifest"] = normalize_manifest(manifest)
        if updates:
            fields = sorted(updates)
            updates["event"] = ("edited", {"fields": fields})
            state = _change(row, **updates)
        else:
            state = row.state
        db.commit()
        return state


def _seconds_between(start, end):
    try:
        return max(0.0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def _close_agent_wait(state, now=None):
    """Stop the agent-wait clock and accumulate it so budgets measure execution."""
    since = state.get("agent_wait_since")
    if not since:
        return {"agent_wait_since": None}
    waited = max(0.0, (now if now is not None else time.time()) - float(since))
    total = float(state.get("agent_wait_total_sec") or 0.0) + waited
    return {"agent_wait_since": None, "agent_wait_total_sec": round(total, 3)}


def campaign_elapsed_sec(state):
    """Active wall-clock time, excluding paused periods.

    Manual campaign containers keep ``elapsed_sec`` at zero even though their
    lifecycle timestamps are complete.
    Fall back to ``started_at``/``finished_at`` so reports do not show ``0s``
    for a run that actually lasted over a minute.
    """
    elapsed = float(state.get("elapsed_sec") or 0.0)
    if state.get("status") == "running" and state.get("running_since"):
        elapsed += _seconds_between(state["running_since"], _now())
    if elapsed <= 0:
        started = state.get("started_at")
        finished = state.get("finished_at")
        if started and finished:
            elapsed = _seconds_between(started, finished)
        elif started and state.get("status") == "running":
            elapsed = _seconds_between(started, _now())
    wait_total = float(state.get("agent_wait_total_sec") or 0.0)
    since = state.get("agent_wait_since")
    if since:
        wait_total += max(0.0, time.time() - float(since))
    return round(max(0.0, elapsed - wait_total), 3)


def _clock_updates(state, target, now):
    elapsed = float(state.get("elapsed_sec") or 0.0)
    if state.get("status") == "running" and state.get("running_since"):
        elapsed += _seconds_between(state["running_since"], now)
    if target == "running":
        return {"elapsed_sec": elapsed, "running_since": now}
    return {"elapsed_sec": elapsed, "running_since": None}


def _lifecycle(campaign_id, target, allowed, action, actor="api",
               timestamp_field="finished_at", detail=None, close_agent_wait=False,
               **extra):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        _require(row, allowed, action)
        now = _now()
        payload = {"status": target, "actor": actor}
        if detail:
            payload.update(detail)
        updates = {
            "status": target,
            "event": (action, payload),
            **_clock_updates(row.state, target, now),
        }
        if timestamp_field:
            updates[timestamp_field] = now
        if close_agent_wait:
            updates.update(_close_agent_wait(row.state))
        updates.update(extra)
        state = _change(row, **updates)
        db.commit()
        return state


def approve_campaign(campaign_id, actor="api", note=None):
    extra = {"approved_at": _now(), "approved_by": actor}
    if note:
        extra["approval_note"] = str(note)[:500]
    return _lifecycle(campaign_id, "approved", {"draft"}, "approve", actor,
                      None, **extra)


def start_campaign(campaign_id, actor="api"):
    return _lifecycle(campaign_id, "running", {"approved"}, "start", actor,
                      None, started_at=_now())


def pause_campaign(campaign_id, actor="api"):
    return _lifecycle(campaign_id, "paused", {"running"}, "pause", actor, None,
                      close_agent_wait=True)


def record_agent_wait(campaign_id, since):
    """Remember when the campaign started waiting for an agent candidate."""
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        if row.state.get("agent_wait_since"):
            return row.state
        state = _change(row, agent_wait_since=float(since))
        db.commit()
        return state


def pause_agent_wait_timeout(campaign_id, waited_sec, timeout_sec, actor="system"):
    """Pause instead of letting the runner pick a candidate the agent owes."""
    return _lifecycle(
        campaign_id, "paused", {"running"}, "agent_wait_timeout", actor, None,
        detail={"waited_sec": round(float(waited_sec), 1),
                "timeout_sec": float(timeout_sec)},
        close_agent_wait=True,
    )


def resume_campaign(campaign_id, actor="api"):
    return _lifecycle(campaign_id, "running", {"paused"}, "resume", actor, None,
                      close_agent_wait=True)


def stop_campaign(campaign_id, actor="api"):
    state = _lifecycle(campaign_id, "stopped", {"draft", "approved", "running", "paused"},
                       "stop", actor, close_agent_wait=True)
    _cancel_active_run(state)
    return state


def _runs():
    # Lazy so the campaign state machine never loads the hardware stack.
    from automation.runs import service as experiment_runs
    return experiment_runs


def _cancel_active_run(state, failure_class="operator_stopped"):
    """Cut an in-flight experiment and close its candidate when stopped."""
    active = next((c for c in state.get("candidates") or []
                   if c.get("status") == "running" and c.get("run_id")), None)
    if not active:
        return
    run_id = active["run_id"]
    try:
        _runs().cancel(run_id)
    except Exception as exc:  # a finished run is fine; never mask the stop
        print(f"[Campaign {state['campaign_id']}] Could not cancel run {run_id}: {exc}")
    try:
        observe_candidate(
            state["campaign_id"], active["candidate_id"], {},
            valid=False, run_id=run_id, failure_class=failure_class,
        )
    except Exception as exc:
        print(f"[Campaign {state['campaign_id']}] Could not close candidate "
              f"{active['candidate_id']}: {exc}")


def complete_campaign(campaign_id, reason=None, actor="system"):
    return _lifecycle(campaign_id, "completed", {"running"}, "completed", actor,
                      completion_reason=reason or "Budget or stopping criteria met.")


def expire_campaign(campaign_id, reason=None, actor="system"):
    """Close a campaign that exceeded its wall-clock budget and cancel its run."""
    state = _lifecycle(
        campaign_id, "completed", {"running", "paused"}, "time_budget_exhausted", actor,
        completion_reason=reason or "Campaign time budget exhausted.",
    )
    _cancel_active_run(state, failure_class="time_budget_exhausted")
    return state


def fail_campaign(campaign_id, reason=None, failure_kind=None, actor="system"):
    return _lifecycle(campaign_id, "failed", {"running", "paused"}, "failed", actor,
                      failure_reason=reason or "Campaign failed.",
                      failure_kind=failure_kind or "campaign_failed")


def record_replan(campaign_id, info, event_type="replan_requested"):
    """Attach re-design evidence (automatic draft or an agent hand-off)."""
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        state = _change(
            row,
            replan=dict(info or {}),
            event=(event_type, info or {}),
        )
        db.commit()
        return state


def delete_campaign(campaign_id):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        if row.status not in FINAL_STATUSES | {"draft"}:
            raise CampaignConflict("Only draft or finished campaigns can be deleted")
        db.delete(row)
        run_events.delete_for(db, "campaign", campaign_id)
        db.commit()
        return {"status": "deleted", "campaign_id": campaign_id}


def _candidate_id(number):
    return f"c{number:04d}"


def objective_value(manifest, metrics):
    """Scalar objective for ranking.

    A campaign either names one metric or supplies weighted terms. Terms are
    linearly scalarized (minimize terms get a negative sign), so the
    best-candidate ledger keeps one comparable value.
    """
    objective = manifest["objective"]
    terms = objective.get("terms")
    if terms:
        total = 0.0
        for term in terms:
            value = (metrics or {}).get(term["metric"])
            if type(value) not in (int, float) or not math.isfinite(value):
                return None
            sign = 1.0 if term["direction"] == "maximize" else -1.0
            total += sign * float(term["weight"]) * float(value)
        target = objective.get("target_value")
        if target is not None:
            return abs(total - float(target))
        return total
    value = (metrics or {}).get(objective["metric"])
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    target = objective.get("target_value")
    if target is not None:
        return abs(float(value) - float(target))
    return float(value)


def submit_candidate(campaign_id, parameters, note=""):
    """Add one agent-chosen candidate, validated against the campaign manifest.

    The agent picks every candidate; the runner still owns execution, budget
    checks and the ledger.
    """
    if not isinstance(parameters, dict):
        raise ValueError("parameters must be an object")
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        _require(row, SUBMIT_STATUSES, "submit a candidate for")
        state = row.state
        manifest = state["manifest"]
        variables = manifest.get("variables") or []
        by_name = {str(variable.get("name")): variable for variable in variables}
        for name in parameters:
            if name not in by_name:
                raise ValueError(f"Unknown variable '{name}'")
        for name, variable in by_name.items():
            if name not in parameters:
                raise ValueError(f"Missing variable '{name}'")
            value = parameters[name]
            kind = str(variable.get("type") or "float")
            if kind == "categorical":
                if value not in (variable.get("values") or []):
                    raise ValueError(f"{name} must be one of {variable.get('values')}")
                continue
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
            if kind == "int" and type(value) is not int:
                raise ValueError(f"{name} must be an integer")
            lower = variable.get("lower")
            upper = variable.get("upper")
            if lower is not None and value < lower:
                raise ValueError(f"{name} is below {lower}")
            if upper is not None and value > upper:
                raise ValueError(f"{name} is above {upper}")
        if not candidate_lib.passes_constraints(parameters, manifest.get("constraints") or []):
            raise ValueError("Parameters violate a variable constraint")
        existing = list(state.get("candidates") or [])
        max_runs = manifest["budget"]["max_runs"]
        effective = sum(1 for candidate in existing if candidate.get("status") != "skipped")
        if effective + 1 > max_runs:
            raise CampaignConflict(
                f"The campaign budget allows {max_runs} runs; {effective} run candidates already exist"
            )
        if len(existing) + 1 > max(max_runs * 20, 50):
            raise CampaignConflict("Too many proposals for this campaign")
        key = candidate_lib.canonical_params(parameters)
        if any(candidate_lib.canonical_params(candidate.get("parameters") or {}) == key
               and candidate.get("status") in ("proposed", "queued", "running")
               for candidate in existing):
            raise CampaignConflict("That candidate is already in flight")
        now = _now()
        candidate = {
            "candidate_id": _candidate_id(len(existing) + 1),
            "parameters": dict(parameters),
            "source": "agent",
            "status": "proposed",
            "predicted": None,
            "observation": None,
            "run_id": None,
            "note": str(note or "")[:500],
            "created_at": now,
            "updated_at": now,
        }
        existing.append(candidate)
        state = _change(
            row, candidates=existing, **_close_agent_wait(state),
            event=("candidate_submitted", {
                "candidate_id": candidate["candidate_id"],
                "parameters": candidate["parameters"],
                "note": candidate["note"],
            }),
        )
        db.commit()
        return {"campaign": state, "candidate": candidate}


def _constraint_violations(manifest, metrics):
    violations = []
    for constraint in manifest.get("constraints") or []:
        if "metric" not in constraint:
            continue
        name = constraint["metric"]
        expected = constraint.get("value")
        actual = metrics.get(name)
        if type(actual) not in (int, float) or not math.isfinite(actual):
            violations.append({"metric": name, "op": constraint.get("op"), "expected": expected,
                               "actual": None, "reason": "missing"})
            continue
        op = constraint.get("op")
        if op == "<=":
            ok = actual <= expected
        elif op == "<":
            ok = actual < expected
        elif op == ">=":
            ok = actual >= expected
        elif op == ">":
            ok = actual > expected
        elif op == "==":
            ok = actual == expected
        else:
            ok = actual != expected
        if not ok:
            violations.append({"metric": name, "op": op, "expected": expected, "actual": actual})
    return violations


def observe_candidate(campaign_id, candidate_id, metrics, valid=True, run_id=None,
                      failure_class=None, failure_detail=None, run_status=None):
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be an object")
    cleaned = {}
    for name, value in metrics.items():
        if type(value) in (int, float) and math.isfinite(value):
            cleaned[str(name)] = float(value)
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        state = row.state
        objective = state["manifest"]["objective"]
        violations = _constraint_violations(state["manifest"], cleaned)
        if valid and violations:
            valid = False
            failure_class = "constraint_violation"
            failure_detail = violations
        if valid and objective_value(state["manifest"], cleaned) is None:
            raise ValueError(f"Observation is missing the objective metric '{objective['metric']}'")
        candidates = [dict(c) for c in state.get("candidates") or []]
        index = next((i for i, c in enumerate(candidates) if c["candidate_id"] == candidate_id), None)
        if index is None:
            raise CampaignNotFound(f"Candidate '{candidate_id}' not found")
        candidate = candidates[index]
        if candidate["status"] not in OBSERVE_STATUSES:
            raise CampaignConflict(f"Candidate '{candidate_id}' already has status '{candidate['status']}'")
        now = _now()
        improved = False
        candidate.update({
            "status": "completed" if valid else "failed",
            "observation": {"metrics": cleaned, "valid": bool(valid),
                            "run_status": run_status,
                            "failure_class": failure_class, "failure_detail": failure_detail,
                            "run_id": run_id},
            "run_id": run_id or candidate.get("run_id"),
            "updated_at": now,
        })
        counters = {**state.get("counters", {})}
        counters["runs_completed" if valid else "runs_failed"] = \
            int(counters.get("runs_completed" if valid else "runs_failed", 0)) + 1
        best = state.get("best")
        if valid:
            value = objective_value(state["manifest"], cleaned)
            better = best is None or (
                value > best["value"] if objective["direction"] == "maximize" else value < best["value"]
            )
            if better:
                improved = True
                best = {
                    "candidate_id": candidate_id, "value": value,
                    "metric": objective["metric"],
                    "metric_value": (cleaned.get(objective["metric"])
                                     if objective["metric"] != "scalarized" else None),
                    "target_value": objective.get("target_value"),
                    "parameters": candidate["parameters"], "run_id": run_id,
                }
        runs_since_improvement = 0 if improved else int(state.get("runs_since_improvement", 0)) + 1
        candidates[index] = candidate
        state = _change(row, candidates=candidates, counters=counters, best=best,
                        runs_since_improvement=runs_since_improvement,
                        event=("candidate_observed",
                                      {"candidate_id": candidate_id, "valid": bool(valid),
                                       "run_id": run_id, "metrics": cleaned}))
        db.commit()
        return {"campaign": state, "candidate": candidate}


def skip_candidate(campaign_id, candidate_id, reason, predicted=None):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        state = row.state
        candidates = [dict(candidate) for candidate in state.get("candidates") or []]
        index = next((i for i, c in enumerate(candidates) if c["candidate_id"] == candidate_id), None)
        if index is None:
            raise CampaignNotFound(f"Candidate '{candidate_id}' not found")
        if candidates[index]["status"] not in OBSERVE_STATUSES:
            raise CampaignConflict(f"Candidate '{candidate_id}' already has status '{candidates[index]['status']}'")
        now = _now()
        candidates[index].update({
            "status": "skipped",
            "observation": {
                "valid": False, "failure_class": "infeasible_preflight",
                "metrics": {}, "reason": reason, "predicted": predicted or {},
            },
            "updated_at": now,
        })
        feasibility_state = {
            "skipped": sum(1 for candidate in candidates if candidate.get("status") == "skipped"),
            "last_reason": reason,
            "last_predicted": predicted or {},
        }
        state = _change(row, candidates=candidates, feasibility=feasibility_state,
                        event=("candidate_skipped",
                                      {"candidate_id": candidate_id, "reason": reason,
                                       "predicted": predicted or {}}))
        db.commit()
        return {"campaign": state, "candidate": candidates[index]}


def mark_candidate_running(campaign_id, candidate_id, run_id):
    with _lock, SessionLocal() as db:
        row = _find(db, campaign_id)
        state = row.state
        candidates = [dict(c) for c in state.get("candidates") or []]
        index = next((i for i, c in enumerate(candidates) if c["candidate_id"] == candidate_id), None)
        if index is None:
            raise CampaignNotFound(f"Candidate '{candidate_id}' not found")
        if candidates[index]["status"] != "proposed":
            raise CampaignConflict(f"Candidate '{candidate_id}' is not proposed")
        now = _now()
        candidates[index].update({"status": "running", "run_id": run_id, "updated_at": now})
        counters = {**state.get("counters", {})}
        counters["runs_started"] = int(counters.get("runs_started", 0)) + 1
        state = _change(row, candidates=candidates, counters=counters,
                        event=("candidate_started",
                                      {"candidate_id": candidate_id, "run_id": run_id}))
        db.commit()
        return {"campaign": state, "candidate": candidates[index]}


def recover_interrupted():
    """Pause campaigns that were running when the backend stopped.

    The experiment executor separately marks its in-flight run as interrupted.
    A resume reconciles that run from its candidate record; no physical command
    is replayed on startup.
    """
    with _lock, SessionLocal() as db:
        rows = db.scalars(select(CampaignDB).where(CampaignDB.status == "running"))
        changed = []
        for row in rows:
            state = _change(row, status="paused",
                            event=("backend_restarted",
                                          {"reason": "Backend restarted while the campaign was running."}))
            changed.append(state["campaign_id"])
        db.commit()
        return changed


def campaign_bundle(campaign_id):
    """ZIP with the campaign state, report and any available run samples.

    The bundle is the reviewer artifact: it must be possible to reconstruct why
    each candidate ran and what it observed without the live database.
    """
    state = get_campaign(campaign_id)
    report = campaign_report(campaign_id)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("campaign.json", json.dumps(state, indent=2, sort_keys=True))
        archive.writestr("report.json", json.dumps(report, indent=2, sort_keys=True))
        with SessionLocal() as db:
            history = run_events.all_events(db, "campaign", campaign_id)
        archive.writestr("events.json", json.dumps(history, indent=2, sort_keys=True))
        archive.writestr(
            "README.txt",
            "Campaign bundle: campaign.json (manifest, candidates, observations, recent events), "
            "events.json (full event history), report.json (ranked results, diagnostics) and runs/<run_id>/samples.csv when available."
            + chr(10),
        )
        run_ids = [c.get("run_id") for c in state.get("candidates") or [] if c.get("run_id")]
        if run_ids:
            runs = _runs()
            for run_id in run_ids:
                try:
                    path = runs.get_samples_path(run_id)
                except Exception:
                    continue
                archive.write(path, f"runs/{run_id}/samples.csv")
    return buffer.getvalue()


def campaign_report(campaign_id):
    from automation import campaign_audit

    state = get_campaign(campaign_id)
    candidates = state.get("candidates") or []
    objective = state["manifest"]["objective"]
    by_status = {}
    for candidate in candidates:
        by_status[candidate["status"]] = by_status.get(candidate["status"], 0) + 1
    scored = []
    for candidate in candidates:
        observation = candidate.get("observation") or {}
        value = objective_value(state["manifest"], observation.get("metrics") or {}) \
            if observation.get("valid") else None
        if value is not None:
            scored.append({"candidate_id": candidate["candidate_id"],
                           "parameters": candidate["parameters"],
                           "value": value,
                           "run_id": candidate.get("run_id")})
    scored.sort(key=lambda item: item["value"], reverse=objective["direction"] == "maximize")
    budget = state["manifest"]["budget"]
    run_candidates = [candidate for candidate in candidates if candidate.get("status") != "skipped"]
    elapsed = campaign_elapsed_sec(state)
    time_budget = budget.get("max_total_sec")
    used_runs = len([
        candidate for candidate in run_candidates
        if candidate.get("run_id") or candidate.get("observation")
    ])
    return {
        "campaign_id": campaign_id,
        "name": state["name"],
        "status": state["status"],
        "objective": objective,
        "budget": {
            **budget,
            "used_runs": used_runs,
            "proposed_runs": len([
                candidate for candidate in run_candidates
                if candidate.get("status") == "proposed"
            ]),
            "generated_proposals": len(run_candidates),
            "skipped_proposals": len(candidates) - len(run_candidates),
            "remaining_runs": max(0, budget["max_runs"] - used_runs),
            "elapsed_sec": elapsed,
            "remaining_sec": (max(0.0, float(time_budget) - elapsed)
                              if time_budget is not None else None),
        },
        "candidate_status": by_status,
        "best": state.get("best"),
        "failure_kind": state.get("failure_kind"),
        "failure_reason": state.get("failure_reason"),
        "feasibility": state.get("feasibility"),
        "replan": state.get("replan"),
        "ranked_candidates": scored[:10],
        "failures": [{"candidate_id": c["candidate_id"], "parameters": c["parameters"],
                      "failure_class": (c.get("observation") or {}).get("failure_class"),
                      "run_id": c.get("run_id")}
                     for c in candidates if c["status"] == "failed"],
        "skipped": [{"candidate_id": c["candidate_id"], "parameters": c["parameters"],
                     "reason": (c.get("observation") or {}).get("reason"),
                     "predicted": (c.get("observation") or {}).get("predicted")}
                    for c in candidates if c["status"] == "skipped"],
        "audit": campaign_audit.audit_campaign(state),
        "recent_events": state.get("events") or [],
        "created_at": state["created_at"],
        "updated_at": state["updated_at"],
    }
