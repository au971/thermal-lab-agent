"""Persistent, operator-approved thermal measurements."""

import csv
import math
import os
import json
import shutil
import urllib.request
from time import time
from pathlib import Path

from sqlalchemy import select

from config import get as get_config
from database import SessionLocal
from models import CampaignDB, ExperimentBatchDB, ExperimentRunDB
from core.power_supply import power_ctrl
from automation import controller as temperature
from automation.control import runtime as temperature_runtime
from automation import loop_plan, loop_runs
from automation.runs import events as run_events
from automation.runs import executor, store
from services.plan_service import find_best_matching_plan
from services.steady_state_analysis import STEADY_STATE_CRITERIA


PENDING = store.PENDING
IN_FLIGHT = store.IN_FLIGHT
_lock = store.lock

RunNotFound = store.RunNotFound
RunConflict = store.RunConflict


def _now():
    return store.now()


def _output(state="unknown", voltage=None, current=None, observed_at=None):
    return store.output(state, voltage, current, observed_at)


def _find(db, run_id):
    return store.find(db, run_id)


def _change(row, event=None, **updates):
    return store.change(row, event=event, **updates)


def _update(run_id, event=None, **updates):
    return store.update(run_id, SessionLocal, event=event, **updates)


def _newest(db, statuses=None):
    return store.newest(db, statuses)


def steady_state_template():
    """The tested copper-plate recipe lives in a JSON template, not in code."""
    path = Path(__file__).resolve().parents[1] / "templates" / "steady_state.json"
    return json.loads(path.read_text(encoding="utf-8"))


def propose_steady_state(cam_id, request_id=None, profile_name=None,
                         ignore_run_id=None, parent_run_id=None,
                         agent_silent=False):
    template = steady_state_template()
    plan = {
        "target_c": template["target_c"],
        # The template's limits are the ones that run: max_power_w caps the
        # drive, trip_power_w stops on sustained measured power, max_temp_c
        # is the controller cutoff.
        "max_power_w": template["max_power_w"],
        "trip_power_w": template["trip_power_w"],
        "max_temp_c": template["max_temp_c"],
        "profile_name": profile_name,
        "voltage_limit_v": template["voltage_limit_v"],
        "current_limit_a": template["current_limit_a"],
        "expected_resistance_ohm": list(template["expected_resistance_ohm"]),
        "cam_id": cam_id, "channel": template["channel"],
        "device_id": power_ctrl.active,
        "baseline_sec": template["baseline_sec"],
        "ramp_sec": template["ramp_sec"],
        "hold_sec": template["hold_sec"],
        "cool_sec": template["cool_sec"],
        "sample_sec": template["sample_sec"],
        "criteria": STEADY_STATE_CRITERIA,
        "parent_run_id": parent_run_id, "agent_silent": agent_silent,
    }
    return _save_proposal(plan, request_id, ignore_run_id=ignore_run_id)


def propose_spec(cfg, ignore_run_id=None, check_only=False):
    """Validate a spec and save it as a proposal.

    ``check_only`` runs every check and returns the plan without saving, so a
    protocol can be refused before its run record exists. Without
    ``max_total_sec`` the budget is the planned duration times the attempts.
    """
    raw_safety = cfg.get("safety") or {}
    limits = temperature.device_safety_limits()
    power = raw_safety.get("max_power_w")
    if type(power) not in (int, float) or not math.isfinite(power) or not 1 <= power <= limits["max_power_w"]:
        raise ValueError("Supply a max_power_w between 1 W and the hardware limit")
    # Only the power budget is a per-run choice. The voltage, current and
    # temperature limits default to the active supply / safety envelope; they
    # can still be lowered explicitly, but are not required on every run.
    safety = {
        "max_power_w": float(power),
        "max_temp_c": raw_safety.get("max_temp_c", limits["max_temp_c"]),
        "max_voltage_v": raw_safety.get("max_voltage_v", limits["max_voltage_v"]),
        "max_current_a": raw_safety.get("max_current_a", limits["max_current_a"]),
    }
    for key in ("max_temp_c", "max_voltage_v", "max_current_a"):
        value = safety[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= limits[key]:
            raise ValueError(f"Supply a positive {key} within the hardware limit")
    cfg["safety"] = safety
    if cfg["channel"] not in ("CH1", "CH2") or (power_ctrl.active == "mp711057" and cfg["channel"] != "CH1"):
        raise ValueError("Invalid output for the selected supply")
    for item in cfg["steps"]:
        until = item.get("until", {})
        if not isinstance(until, dict) or until.keys() - {"max_sec", "temp_below", "temp_at_least", "temp_stable"}:
            raise ValueError("Unknown stop condition")
        if "temp_stable" in until and type(until["temp_stable"]) is not bool:
            raise ValueError("temp_stable must be boolean")
        for key, value in {**item, **until}.items():
            if key in ("duration_sec", "max_sec", "temp_below", "temp_at_least", "power_w", "target_c"):
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError(f"Invalid {key}")
                if key in ("duration_sec", "max_sec") and not 1 <= value <= 7200:
                    raise ValueError(f"{key} must be between 1 and 7200 seconds")
    norm = temperature._normalize_spec(cfg)
    steps = norm["steps"]
    for original, step in zip(cfg["steps"], steps):
        for key in ("power_w", "target_c"):
            if key in original and step.get(key) != original[key]:
                raise ValueError(f"{key} outside the approved envelope")
        until = step["until"]
        if not until.get("max_sec") or not math.isfinite(until["max_sec"]):
            raise ValueError("Each step needs a finite time limit")
    if cfg["criterion"] == "steady_holds" and not any(s["type"] == "hold_temp" for s in steps):
        raise ValueError("Steady-state evidence requires a temperature hold")
    plan_id = str(cfg.get("plan_id") or "").strip()
    if not plan_id:
        raise ValueError(
            "A plan_id is required: the run mirrors its samples into the project plan so the chart, table and export keep working"
        )
    # The agent sometimes passes the plan's display name rather than its id.
    # Resolve it now; otherwise the observer silently fails to mirror samples
    # into the plan and the chart stays empty for the run.
    with SessionLocal() as db:
        matched_plan = find_best_matching_plan(db, plan_id)
        if not matched_plan:
            raise ValueError(f"No matching experiment plan found: '{plan_id}'")
        plan_id = matched_plan.plan_id
    if cfg["criterion"] == "steady_holds":
        if any(s["until"].get("temp_stable") for s in steps if s["type"] == "hold_temp"):
            raise ValueError("Use a timed hold for steady-state evidence; the short temperature-stable trigger ends too early")
    duration = sum(s["until"]["max_sec"] for s in steps)
    if cfg.get("max_total_sec") is None:
        cfg["max_total_sec"] = float(duration * max(1, int(cfg.get("max_attempts") or 1)))
    if duration > cfg["max_total_sec"]:
        raise ValueError(
            f"The first attempt needs up to {duration:.0f} s (sum of the step time limits) "
            f"but max_total_sec is {cfg['max_total_sec']:.0f} s; raise max_total_sec or shorten the steps")
    bounds = get_config("thermal_heater_resistance_ohm")
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or not all(type(r) in (int, float) and math.isfinite(r) for r in bounds)
            or not 0 < bounds[0] <= bounds[1]):
        raise ValueError("Configure the connected heater resistance range in thermal_heater_resistance_ohm")
    low, high = bounds
    voltage = math.floor(safety["max_voltage_v"] * 1000) / 1000
    if voltage <= 0:
        raise ValueError("Voltage cap is below the supply resolution")
    # The current ceiling must respect the power cap on a resistive heater.
    # Using max_power/max_voltage assumed the supply always runs at max voltage,
    # which derated a 16 W cap to 0.533 A and limited the 27 ohm heater to ~7.9 W.
    # At the low end of the configured resistance range, I = sqrt(P/R) is the
    # current that actually reaches the power cap; the controller still enforces
    # P = I*V dynamically against the measured resistance.
    current_from_power = math.sqrt(safety["max_power_w"] / low)
    current = math.floor(min(safety["max_current_a"], current_from_power) * 1000) / 1000
    if min(current, voltage / high) <= 0.02:
        raise ValueError("These supply limits are too low for the resistance probe")
    for step in steps:
        if step["type"] == "hold_power" and step["power_w"] > min(voltage ** 2 / low, current ** 2 * high):
            raise ValueError("Power step is unreachable on the heater with these voltage/current limits; choose limits for the load resistance")
    spec = {"name": cfg["name"], "channel": cfg["channel"], "cam_id": cfg["cam_id"], "steps": steps,
            "sample_sec": norm["sample_sec"], "plan_id": plan_id,
            "profile_name": norm.get("profile_name"),
            "environment_note": str(cfg.get("environment_note") or "").strip() or None,
            "safety": {**safety, "max_voltage_v": voltage, "max_current_a": current}}
    plan = {"name": cfg["name"], "spec": spec, "criterion": cfg["criterion"],
            "criteria": STEADY_STATE_CRITERIA if cfg["criterion"] == "steady_holds" else {},
            "cam_id": cfg["cam_id"], "channel": cfg["channel"], "device_id": power_ctrl.active,
            "max_temp_c": safety["max_temp_c"], "max_power_w": safety["max_power_w"],
            "expected_resistance_ohm": list(bounds), "sample_sec": norm["sample_sec"],
            "max_attempts": cfg["max_attempts"], "max_total_sec": cfg["max_total_sec"],
            "reviewer_provider": cfg.get("reviewer_provider"), "reviewer_model": cfg.get("reviewer_model"),
            "planned_sec": duration, "plan_id": plan_id,
            "campaign_id": cfg.get("campaign_id"), "candidate_id": cfg.get("candidate_id"),
            "session_id": cfg.get("session_id"),
            "parent_run_id": cfg.get("parent_run_id"),
            "task_id": cfg.get("task_id"),
            "agent_silent": cfg.get("agent_silent")}
    if check_only:
        return plan
    return _save_proposal(plan, cfg["request_id"], ignore_run_id=ignore_run_id)


def _batch_id(db):
    return store.batch_id(db, temperature_runtime.DATA_DIR)


def _save_proposal(plan, request_id, ignore_run_id=None):
    with _lock, SessionLocal() as db:
        if request_id:
            existing = db.scalar(select(ExperimentRunDB).where(ExperimentRunDB.request_id == request_id))
            if existing:
                if existing.state["plan"] != plan:
                    raise RunConflict("This request ID already has a different proposal")
                return existing.state
        pending = next(
            (row for row in db.scalars(select(ExperimentRunDB).where(
                ExperimentRunDB.status.in_(PENDING)))
             if row.run_id != ignore_run_id),
            None,
        )
        if pending:
            if pending.state["plan"] != plan or "spec" in plan:
                raise RunConflict("Another experiment is awaiting approval or running")
            return pending.state
        run_id = _batch_id(db)
        created_at = _now()
        state = {
            "run_id": run_id, "batch_id": run_id, "status": "awaiting_approval", "phase": "awaiting_approval",
            "request_id": request_id,
            "campaign_id": plan.get("campaign_id"), "candidate_id": plan.get("candidate_id"),
            "parent_run_id": plan.get("parent_run_id"),
            "agent_silent": bool(plan.get("agent_silent")),
            "plan": plan, "latest": None, "outcome": None, "reason": None,
            "output": _output(), "data_url": None, "cancel_requested": False,
            "created_at": created_at, "updated_at": created_at, "approved_at": None,
        }
        db.add(ExperimentBatchDB(batch_id=run_id, run_id=run_id))
        row = ExperimentRunDB(run_id=run_id, request_id=request_id, status=state["status"],
                              created_at=created_at, state=state)
        db.add(row)
        db.commit()
        return state


def derive_conclusion(state):
    """The explicit decision a protocol recorded with ``lab.decide``, or None.

    Built-in recipes record facts only; the agent gives the conclusion in the
    conversation. A spec criterion's ``met`` flag stays in the outcome as a
    fact and is no longer shown as a verdict.
    """
    science = state.get("science") or {}
    return science.get("decision")


def get_run(run_id):
    """Run state plus its most recent events (full history: run_event_page)."""
    with SessionLocal() as db:
        row = _find(db, run_id)
        state = {**row.state, "events": run_events.recent(db, "run", row.run_id)}
    return {**state, "conclusion": derive_conclusion(state)}


def run_event_page(run_id, after=0, limit=200):
    with SessionLocal() as db:
        row = _find(db, run_id)
        return run_events.page(db, "run", row.run_id, after=after, limit=limit)


SCIENCE_FIELDS = {"question", "hypothesis", "expected", "observed",
                  "uncertainty", "decision", "next", "notes"}


def annotate_science(run_id, science, actor="agent"):
    """Merge structured scientific notes into any run record."""
    if not isinstance(science, dict):
        raise ValueError("science must be an object")
    unknown = set(science) - SCIENCE_FIELDS
    if unknown:
        raise ValueError("Unknown science fields: " + ", ".join(sorted(unknown)))
    with _lock, SessionLocal() as db:
        row = _find(db, run_id)
        merged = {**(row.state.get("science") or {}),
                  **{k: v for k, v in science.items() if v is not None}}
        state = _change(row, science=merged,
                        event=("science", {"actor": actor, "fields": sorted(science)}))
        db.commit()
    _refresh_note(state)
    return state


def _refresh_note(state):
    """A finished run's science lives in the lab notebook too (one note per run)."""
    if not state.get("run_id") or state.get("status") in (
            None, "awaiting_approval", "queued", "running", "paused"):
        return
    try:
        from services import lab_notes  # noqa: PLC0415

        plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
        lab_notes.record_protocol_run(
            state.get("run_id"), state.get("science"), status=state.get("status"),
            exit_reason=state.get("exit_reason"), name=plan.get("name"),
            campaign_id=state.get("campaign_id") or plan.get("campaign_id"),
            session_id=plan.get("session_id"))
    except Exception as exc:  # noqa: BLE001 - the annotation is already saved
        print(f"[Runs] could not refresh the lab note for {state.get('run_id')}: {exc}")


_CAMPAIGN_STATUS = {
    "draft": "awaiting_approval", "approved": "queued", "running": "running",
    "paused": "paused", "completed": "succeeded", "stopped": "cancelled",
    "failed": "failed",
}


def _campaign_nodes(status=None, query_text="", plan_id=None):
    """Campaigns are first-class nodes in the run tree.

    They keep their own table (the search engine owns manifest, candidates and
    ledger), but the run projector presents them as ``kind="campaign"`` rows so
    the Runs panel and the agent see one tree.
    """
    if plan_id:
        return []
    with SessionLocal() as db:
        rows = list(db.scalars(select(CampaignDB).order_by(CampaignDB.created_at.desc())))
    nodes = []
    for row in rows:
        state = row.state or {}
        display_status = _CAMPAIGN_STATUS.get(row.status, row.status)
        if status and display_status != status and row.status != status:
            continue
        name = str(state.get("name") or "Campaign")
        if query_text:
            haystack = " ".join([name, str(state.get("description") or ""),
                                 row.campaign_id]).lower()
            if query_text not in haystack:
                continue
        nodes.append({
            "run_id": row.campaign_id,
            "name": name,
            "status": display_status,
            "campaign_status": row.status,
            "kind": "campaign",
            "created_at": row.created_at,
            "updated_at": state.get("updated_at") or row.created_at,
            "plan_id": state.get("plan_id"),
            "session_id": state.get("session_id"),
            "campaign_id": row.campaign_id,
            "candidate_id": None,
            "parent_run_id": state.get("parent_campaign_id"),
            "linked_runs": [],
            "outcome": state.get("best"),
            "science": {},
            "reason": state.get("reason"),
            "manual": bool(state.get("manual")),
            "source": state.get("source") or ("manual" if state.get("manual") else "campaign"),
        })
    return nodes


def project_runs(plan_id=None, limit=None, kind=None, status=None, query=None):
    query_text = str(query or "").strip().lower()
    query = select(ExperimentRunDB)
    if plan_id:
        query = query.where(ExperimentRunDB.state["plan"]["plan_id"].as_string() == plan_id)
    if status:
        query = query.where(ExperimentRunDB.status == status)
    with SessionLocal() as db:
        rows = list(db.scalars(query.order_by(ExperimentRunDB.created_at.desc())))
    runs = []
    for row in rows:
        run_kind = row.state.get("kind") or ("spec" if "spec" in (row.state.get("plan") or {}) else "target")
        if kind and run_kind != kind:
            continue
        plan = row.state.get("plan") or {}
        if query_text:
            haystack = " ".join([
                str(plan.get("name") or ""), str(plan.get("plan_id") or ""),
                str(row.state.get("reason") or ""),
                json.dumps(row.state.get("science") or {}, ensure_ascii=False),
                json.dumps(row.state.get("outcome") or {}, ensure_ascii=False),
            ]).lower()
            if query_text not in haystack:
                continue
        runs.append({
            "run_id": row.run_id,
            "name": plan.get("name") or "Experiment",
            "status": row.status,
            "kind": run_kind,
            "created_at": row.state.get("created_at"),
            "updated_at": row.state.get("updated_at"),
            "plan_id": plan.get("plan_id"),
            "campaign_id": row.state.get("campaign_id") or plan.get("campaign_id"),
            "candidate_id": row.state.get("candidate_id") or plan.get("candidate_id"),
            "parent_run_id": row.state.get("parent_run_id") or plan.get("parent_run_id"),
            "linked_runs": row.state.get("linked_runs") or [],
            "task_id": row.state.get("task_id") or plan.get("task_id"),
            "task_title": plan.get("task_title"),
            "session_id": plan.get("session_id"),
            "outcome": row.state.get("outcome"),
            "science": row.state.get("science") or {},
            "reason": row.state.get("reason"),
        })
    campaigns = _campaign_nodes(status=status, query_text=query_text, plan_id=plan_id) \
        if kind in (None, "campaign") else []
    if kind != "campaign":
        for run in runs:
            if run.get("campaign_id") and not run.get("parent_run_id"):
                run["parent_run_id"] = run["campaign_id"]
    # One row per user-facing experiment. A protocol is the experiment; the
    # spec/loop/target runs it started are execution records shown in the detail.
    kinds = {run["run_id"]: run["kind"] for run in runs}
    for run in runs:
        run["conclusion"] = derive_conclusion(row.state)
        parent = run.get("parent_run_id")
        run["role"] = ("execution" if parent and kinds.get(parent) == "protocol"
                       else "experiment")
    for node in campaigns:
        node["role"] = "campaign"
    merged = campaigns if kind == "campaign" else runs + campaigns
    merged.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    if limit is not None:
        merged = merged[:int(limit)]
    return merged


def get_latest_run():
    with SessionLocal() as db:
        row = _newest(db, {"queued", "running"}) or _newest(db, PENDING) or _newest(db)
        if row is None:
            return None
        return {**row.state, "conclusion": derive_conclusion(row.state)}


def _sample_file(run_id):
    return Path(temperature_runtime.DATA_DIR) / run_id / "samples.csv"


def _owned_batch(state, batch_id):
    current = state.get("batch_id", state["run_id"])
    if batch_id and batch_id != current and not any(a["batch_id"] == batch_id for a in state.get("attempts", [])):
        raise RunNotFound("Batch does not belong to this experiment")
    return batch_id or current


def _sample_points(path):
    points = []
    if not path.is_file():
        return points
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            try:
                elapsed = float(row["elapsed_s"])
                power = float(row.get("power_w") or 0.0)
                temp = float(row["temp_c"])
            except (ValueError, TypeError, KeyError):
                continue
            valid = row.get("valid_temperature")
            if valid is not None and valid != "1":
                temp = None
            if math.isfinite(elapsed) and math.isfinite(power):
                points.append([elapsed, temp, power])
    return points


def _linked_sample_batches(state):
    """Resolve linked child runs to the batch that owns their samples.

    A child run's sample file is keyed by its ``batch_id`` (usually the run id,
    but the executor may use a separate batch). A protocol with several
    measurements therefore owns several batches.
    """
    batches = []
    parent = state.get("run_id")
    for link in state.get("linked_runs") or []:
        child = str((link or {}).get("run_id") or "")
        if not child:
            continue
        batch = child
        if child != parent:
            try:
                linked = get_run(child)
                batch = str(linked.get("batch_id") or child)
            except RunNotFound:
                batch = child
        batches.append({"run_id": child, "batch_id": batch})
    return batches


def _protocol_batch(state, batch_id=None):
    batches = _linked_sample_batches(state)
    if batch_id:
        chosen = next((batch for batch in batches
                       if batch["batch_id"] == batch_id or batch["run_id"] == batch_id), None)
        if chosen is None:
            raise RunNotFound("This batch does not belong to the protocol run")
        return chosen
    with_file = next((batch for batch in batches
                      if _sample_file(batch["batch_id"]).is_file()), None)
    return with_file or (batches[0] if batches else None)


def get_samples_path(run_id, batch_id=None):
    state = get_run(run_id)
    if state.get("kind") == "protocol":
        chosen = _protocol_batch(state, batch_id)
        if chosen is None:
            raise RunNotFound("This protocol has no controller sample batch")
        path = _sample_file(chosen["batch_id"])
        if not path.is_file():
            raise RunNotFound("No samples are available for this batch yet")
        return path
    if state.get("kind") == "autonomous_loop":
        raise RunNotFound("This run does not own a single sample batch")
    path = _sample_file(_owned_batch(state, batch_id or (run_id if run_id != state["run_id"] else None)))
    if not path.is_file():
        raise RunNotFound("No raw samples are available for this batch")
    return path


def measurements(run_id, batch_id=None):
    state = get_run(run_id)
    if state.get("kind") == "protocol":
        chosen = _protocol_batch(state, batch_id)
        if chosen is None:
            return {"run_id": run_id, "batch_id": None, "points": []}
        return {"run_id": run_id, "batch_id": chosen["batch_id"],
                "points": _sample_points(_sample_file(chosen["batch_id"]))}
    if state.get("kind") == "autonomous_loop":
        return {"run_id": run_id, "batch_id": None, "points": []}
    batch = _owned_batch(state, batch_id or (run_id if run_id != state["run_id"] else None))
    return {"batch_id": batch, "points": _sample_points(_sample_file(batch))}


def approve(run_id):
    loop_plan_payload = None
    campaign_id = None
    approved_protocol = None
    with _lock, SessionLocal() as db:
        row = _find(db, run_id)
        if row.status != "awaiting_approval":
            return row.state
        kind = row.state.get("kind") or (row.state.get("plan") or {}).get("kind")
        if kind == "autonomous_loop":
            state = _change(row, status="queued", phase="queued",
                            approved_at=_now(), attempts=[], deadline=None)
            db.commit()
            loop_plan_payload = state["plan"]
            campaign_id = state.get("campaign_id") or state["plan"].get("campaign_id")
        elif kind == "protocol":
            state = _change(row, status="queued", phase="queued", approved_at=_now())
            db.commit()
            approved_protocol = state["run_id"]
        else:
            state = _change(row, status="queued", phase="queued", approved_at=_now(), attempts=[],
                            deadline=time() + row.state["plan"]["max_total_sec"] if "spec" in row.state["plan"] else None)
            db.commit()
            campaign_id = state.get("campaign_id") or state.get("plan", {}).get("campaign_id")
            executor.start(run_id, state["plan"])
            return state

    if approved_protocol is not None:
        from automation import protocol_runs
        protocol_runs.launch(approved_protocol)
        return get_run(approved_protocol)

    from automation import loop as loop_engine
    from core.video import get_video_manager
    from services.loop_io import LabOsLoopIo
    try:
        runner = loop_engine.start(
            LabOsLoopIo(get_video_manager()), loop_plan_payload, run_id=run_id,
            campaign_id=campaign_id,
        )
    except Exception as exc:
        loop_runs.finish_loop_run(
            run_id, "failed", f"Could not start the loop: {exc}", exit_reason="error",
        )
        raise RunConflict(str(exc)) from exc
    if runner is None:
        loop_runs.finish_loop_run(
            run_id, "failed", "The autonomous loop is already running.", exit_reason="error",
        )
        raise RunConflict("The autonomous loop is already running")
    return get_run(run_id)


def retry(run_id):
    """Re-queue a finished run as a new attempt that needs approval again.

    Resuming mid-run is unsafe (the specimen may still be warm and the supply
    state is uncertain), so a retry always starts a fresh attempt from the
    beginning with the same approved spec.
    """
    with _lock, SessionLocal() as db:
        row = _find(db, run_id)
        if row.status in PENDING:
            raise RunConflict("The experiment is still active")
        plan = row.state.get("plan") or {}
        if plan.get("kind") == "autonomous_loop":
            raise RunConflict("Autonomous loop runs cannot be retried; start a new loop.")
        if plan.get("kind") == "protocol":
            raise RunConflict("Protocol runs cannot be retried; run the protocol again.")
        if not plan.get("plan_id"):
            raise RunConflict("This run has no project plan to record into")
        batch = _batch_id(db)
        state = _change(
            row, status="awaiting_approval", phase="awaiting_approval", batch_id=batch,
            approved_at=None, reason=None, outcome=None, latest=None, attempts=[],
            cancel_requested=False, deadline=None, current_spec=None, data_url=None,
        )
        db.commit()
    return state


def delete(run_id):
    """Permanently delete a finished run, its attempts and its sample files."""
    with _lock, SessionLocal() as db:
        row = _find(db, run_id)
        if row.status in PENDING:
            raise RunConflict("The experiment is still active")
        state = row.state
        run_id = row.run_id
        if state.get("kind") in ("autonomous_loop", "protocol"):
            # Loop samples live under the plan folder and controller data under
            # the controller's run folder; remove the shared record only.
            db.delete(row)
            run_events.delete_for(db, "run", run_id)
            db.commit()
            return {"status": "deleted", "run_id": run_id}
        batches = {state.get("batch_id")} | {a.get("batch_id") for a in state.get("attempts", [])}
        batches.discard(None)
        db.delete(row)
        run_events.delete_for(db, "run", run_id)
        for batch in batches:
            batch_row = db.get(ExperimentBatchDB, batch)
            if batch_row:
                db.delete(batch_row)
        db.commit()
    for batch in batches:
        shutil.rmtree(Path(temperature_runtime.DATA_DIR) / batch, ignore_errors=True)
    return {"status": "deleted", "run_id": run_id}


def start_candidate(cfg):
    """Run one compiled campaign candidate as a protocol (spec recipe).

    The protocol is the candidate's run record; its spec child carries the
    campaign/candidate ids and the samples. Idempotent on ``request_id``.
    """
    from automation import protocol_runs
    from automation.recipes import compile_recipe

    params = {key: cfg.get(key) for key in (
        "steps", "safety", "criterion", "max_attempts", "max_total_sec", "cam_id",
        "channel", "plan_id", "name", "profile_name", "sample_sec", "environment_note",
        "reviewer_provider", "reviewer_model", "campaign_id", "candidate_id",
    ) if cfg.get(key) is not None}
    source = compile_recipe({"shape": "spec", "params": params})
    run_id = protocol_runs.new_run_id()
    try:
        state, existing = protocol_runs.start(
            run_id, cfg.get("name") or "Campaign candidate", source,
            [f"dc:{cfg.get('channel') or 'CH1'}", str(cfg.get("cam_id") or "cam2")], {},
            plan_id=cfg.get("plan_id"), notify_session=False,
            submission_id=cfg.get("request_id"),
            max_duration_sec=int(float(cfg.get("max_total_sec") or 600) + 900),
            campaign_id=cfg.get("campaign_id"), candidate_id=cfg.get("candidate_id"),
        )
    except protocol_runs.RunConflict as exc:
        protocol_runs.clear(run_id)
        raise RunConflict(str(exc)) from exc
    if not existing:
        protocol_runs.launch(run_id)
        return get_run(run_id)
    return state


def candidate_result(run_state):
    """The run that holds a candidate's measurements.

    For a protocol this is its spec child (same campaign/candidate ids); the
    protocol's own status wins when it ended without one.
    """
    if (run_state or {}).get("kind") != "protocol":
        return run_state
    children = [entry.get("run_id") for entry in (run_state.get("linked_runs") or [])
                if entry.get("kind") == "spec" and entry.get("run_id")]
    if not children:
        return run_state
    try:
        return get_run(children[-1])
    except RunNotFound:
        return run_state


def cancel(run_id, pending_only=False):
    with _lock, SessionLocal() as db:
        row = _find(db, run_id)
        run_id = row.run_id
        if row.state.get("kind") == "autonomous_loop" and row.status in IN_FLIGHT:
            from automation import loop as loop_engine
            from services.loop_io import LabOsLoopIo
            loop_engine.stop(LabOsLoopIo(None))
            return row.state
        if row.state.get("kind") == "protocol" and row.status in IN_FLIGHT:
            from automation import protocol_runs
            protocol_runs.request_stop(run_id)
            from automation import controller as temperature_control
            temperature_control.stop_control()
            return row.state
        if row.status == "awaiting_approval":
            state = _change(row, status="cancelled", phase="finished", reason="Cancelled before approval.")
        elif pending_only:
            return row.state
        elif row.status in IN_FLIGHT:
            if row.state["phase"] == "reviewing":
                state = _change(row, status="cancelled", phase="finished", cancel_requested=True,
                                outcome=row.state["attempts"][-1]["outcome"], reason="The operator cancelled the run.")
            else:
                state = _change(row, cancel_requested=True, phase="stopping")
            event = executor.event_for(run_id)
            if event:
                event.set()
        else:
            return row.state
        db.commit()
    if state["status"] == "cancelled":
        campaign_id = state.get("campaign_id") or state.get("plan", {}).get("campaign_id")
        if campaign_id:
            try:
                from automation import campaigns as campaign_service
                campaign_service.finish_manual_run(
                    campaign_id, run_id, "cancelled", reason=state.get("reason"),
                )
            except Exception as exc:
                print(f"[Experiment run {run_id}] Could not close campaign: {exc}")
    if state["status"] in IN_FLIGHT:
        temperature.stop_control(run_id=run_id)
    return state


def recover_interrupted():
    """Record a process restart without replaying any physical commands."""
    manual_campaigns = []
    with _lock, SessionLocal() as db:
        for row in db.scalars(select(ExperimentRunDB).where(ExperimentRunDB.status.in_(IN_FLIGHT))):
            if (row.state or {}).get("kind") == "autonomous_loop":
                reason = "The backend restarted while the autonomous loop was running."
            elif (row.state or {}).get("kind") == "protocol":
                reason = "The backend restarted while an agent protocol was running."
            else:
                reason = ("The hardware backend restarted. This experiment was interrupted "
                          "and DC output state is unknown.")
            state = _change(
                row, status="interrupted", phase="finished", output=_output(),
                reason=reason,
            )
            campaign_id = (state.get("campaign_id") or state.get("plan", {}).get("campaign_id"))
            if campaign_id:
                manual_campaigns.append((campaign_id, state["run_id"]))
        db.commit()
    # A direct/target run owns a manual campaign container. It has no live
    # watcher after the restart, so close it explicitly instead of leaving it
    # paused/draft forever (and so a retry starts from a clean provenance row).
    if manual_campaigns:
        from automation import campaigns as campaign_service  # noqa: PLC0415
        for campaign_id, run_id in manual_campaigns:
            try:
                campaign_service.finish_manual_run(
                    campaign_id, run_id, "interrupted",
                    reason="Backend restarted while the run was active.",
                )
            except Exception as exc:  # noqa: BLE001 - startup must continue
                print(f"[Experiment run {run_id}] Could not close manual campaign: {exc}")
