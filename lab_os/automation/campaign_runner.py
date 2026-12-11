"""Campaign execution loop.

``step_campaign`` is deliberately synchronous and testable: it advances a
campaign by at most one action and returns what happened.  A daemon scheduler
calls it for every running campaign.  Execution compiles candidates into the
existing experiment-run executor; this module never writes a device directly.
"""

import math
import os
import time
from threading import Lock, Thread

from automation import campaigns, processes
from automation.thermal_process import hold_metrics as _hold_metrics


TERMINAL_RUN_STATUSES = {"succeeded", "incomplete", "cancelled", "interrupted", "failed"}
VALID_RUN_STATUSES = {"succeeded", "incomplete"}
PENDING_RUN_STATUSES = {"awaiting_approval", "queued", "running"}

_scheduler = None
_scheduler_lock = Lock()


def _runs():
    # Lazy so importing the campaign layer never loads VISA/serial/cameras.
    from automation.runs import service as experiment_runs
    return experiment_runs


def extract_metrics(run_state, run_service=None, manifest=None):
    """Collect common numeric metrics, then the process-specific ones."""
    metrics = {}
    outcome = run_state.get("outcome") or {}
    for name, value in (outcome.get("metrics") or {}).items():
        if type(value) in (int, float) and math.isfinite(value):
            metrics[str(name)] = float(value)

    points = []
    try:
        data = (run_service or _runs()).measurements(run_state["run_id"], run_state.get("batch_id"))
        points = [p for p in data.get("points") or [] if p[1] is not None]
    except Exception:
        points = []

    metrics["sample_count"] = float(len(points))
    if points:
        temps = [float(p[1]) for p in points]
        powers = [float(p[2]) for p in points]
        metrics.setdefault("final_temp_c", temps[-1])
        metrics.setdefault("max_temp_c", max(temps))
        metrics.setdefault("min_temp_c", min(temps))
        metrics.setdefault("mean_power_w", sum(powers) / len(powers))
        metrics.setdefault("peak_power_w", max(powers))
        metrics.setdefault("duration_sec", float(points[-1][0]))
    try:
        for name, value in processes.extract_metrics(
            manifest or {"template": {"kind": "thermal_spec"}},
            run_state,
            run_service,
        ).items():
            metrics.setdefault(name, value)
    except Exception:  # noqa: BLE001 - process metrics are optional evidence
        pass
    return metrics


def missing_capabilities(state):
    """Capabilities declared by the template but absent from the device registry.

    Only presence is checked: cameras are not streaming before a run, and the
    controller starts them. A missing capability keeps the campaign queued
    instead of consuming a candidate.
    """
    required = processes.required_capabilities(state["manifest"])
    if not required:
        return []
    from devices.service import get_registry
    registry = get_registry()
    return [capability for capability in required if not registry.find(capability=capability)]


def _fail_no_feasible(campaign_id, reason):
    """Hand a dead search back to the agent.

    The campaign pauses with the evidence and waits for the agent to stop or
    replace it.
    """
    state = campaigns.get_campaign(campaign_id)
    feasibility_state = state.get("feasibility") or {}
    info = {
        "status": "awaiting_agent",
        "reason": reason,
        "last_reason": feasibility_state.get("last_reason"),
        "skipped": [
            {"candidate_id": candidate.get("candidate_id"),
             "reason": (candidate.get("observation") or {}).get("reason")}
            for candidate in state.get("candidates") or []
            if candidate.get("status") == "skipped"
        ][:20],
    }
    campaigns.record_replan(campaign_id, info, event_type="replan_requested")
    try:
        campaigns.pause_campaign(campaign_id, actor="system")
    except campaigns.CampaignConflict:
        pass
    return {"action": "awaiting_agent_replan", "reason": reason, "replan": info}


def _should_complete(state):
    manifest = state["manifest"]
    stopping = manifest.get("stopping") or {}
    objective = manifest["objective"]
    best = state.get("best")
    target = stopping.get("target_value")
    if best is not None and target is not None:
        reached = (best["value"] >= target if objective["direction"] == "maximize"
                   else best["value"] <= target)
        if reached:
            return f"Target value {target} reached."
    threshold = stopping.get("max_runs_without_improvement")
    if threshold and int(state.get("runs_since_improvement", 0)) >= int(threshold):
        return f"No improvement in {threshold} runs."
    candidates = state.get("candidates") or []
    run_candidates = [c for c in candidates if c["status"] != "skipped"]
    remaining = [c for c in run_candidates if c["status"] in ("proposed", "running", "queued")]
    if len(run_candidates) >= manifest["budget"]["max_runs"] and not remaining:
        return "Run budget exhausted."
    return None


def _notify_decision(campaign_id, state, run_state=None, reason=None):
    """Wake the agent's session: the campaign is waiting for its decision."""
    session_id = state.get("session_id")
    if not session_id:
        return False
    candidates = state.get("candidates") or []
    used = sum(1 for candidate in candidates if candidate.get("status") != "skipped")
    budget = (state.get("manifest") or {}).get("budget") or {}
    remaining = None
    if budget.get("max_runs") is not None:
        remaining = max(0, int(budget["max_runs"]) - used)
    payload = {
        "event": "campaign_decision",
        "campaign_id": campaign_id,
        "campaign_name": state.get("name"),
        "reason": (reason
                   or ("candidate_finished" if run_state else "waiting_for_first_candidate")),
        "run_id": (run_state or {}).get("run_id"),
        "run_status": (run_state or {}).get("status"),
        "remaining_runs": remaining,
        "best": state.get("best"),
        "needs_agent": True,
    }
    from services.agent_notify import emit_run_event
    return emit_run_event(session_id, payload)


REPEATED_FAILURE_LIMIT = 2


def _repeated_preflight_failures(campaign):
    """Count trailing candidates that failed with the same reason and no samples.

    A profile-ambiguity or camera/serial preflight failure repeats identically
    for every candidate; continuing would only burn the run budget.
    """
    streak = 0
    reason = None
    for candidate in reversed(campaign.get("candidates") or []):
        if candidate.get("status") != "failed":
            break
        observation = candidate.get("observation") or {}
        if (observation.get("metrics") or {}).get("sample_count", 0) > 0:
            break
        detail = observation.get("failure_detail") or observation.get("failure_class")
        if not detail:
            break
        if reason is None:
            reason = detail
        elif detail != reason:
            break
        streak += 1
    return streak, reason


def _observe(campaign_id, candidate, run_state, run_service=None):
    campaign = campaigns.get_campaign(campaign_id)
    metrics = extract_metrics(run_state, run_service, campaign["manifest"])
    status = run_state.get("status")
    valid = status in VALID_RUN_STATUSES and metrics.get("sample_count", 0) > 0
    failure = None if status == "succeeded" else status
    if valid and campaigns.objective_value(campaign["manifest"], metrics) is None:
        valid, failure = False, "metric_unavailable"
    if valid:
        # A valid incomplete run still produced usable metrics; keep the run
        # status as evidence but do not label the candidate as a failure.
        failure = None
    result = campaigns.observe_candidate(
        campaign_id, candidate["candidate_id"], metrics,
        valid=valid, run_id=run_state["run_id"], failure_class=failure,
        failure_detail=None if valid else run_state.get("reason"),
        run_status=status,
    )
    if not valid:
        streak, repeated = _repeated_preflight_failures(result["campaign"])
        if streak >= REPEATED_FAILURE_LIMIT:
            reason = (f"Stopped after {streak} consecutive runs failed before "
                      f"collecting samples: {repeated}")
            campaigns.fail_campaign(campaign_id, reason, failure_kind="preflight")
            return {"action": "failed", "reason": reason, "valid": False, "metrics": metrics}
    reason = _should_complete(result["campaign"])
    if reason:
        campaigns.complete_campaign(campaign_id, reason)
        return {"action": "completed", "reason": reason, "valid": valid, "metrics": metrics}
    _notify_decision(campaign_id, result["campaign"], run_state)
    return {"action": "observed", "valid": valid, "failure_class": failure, "metrics": metrics}


def step_campaign(campaign_id, run_service=None):
    """Advance one campaign by one action. Safe to call repeatedly.

    ``run_service`` is the experiment-run seam used by the simulator and tests;
    production passes None and uses the hardware executor.
    """
    state = campaigns.get_campaign(campaign_id)
    if state.get("manual"):
        return {"action": "manual"}
    status = state["status"]
    if status in campaigns.FINAL_STATUSES:
        return {"action": status}
    if status not in ("running", "paused"):
        return {"action": status}

    max_total_sec = state["manifest"]["budget"].get("max_total_sec")
    if max_total_sec is not None:
        elapsed = campaigns.campaign_elapsed_sec(state)
        if elapsed >= float(max_total_sec):
            reason = (f"Campaign time budget exhausted: {elapsed:.0f}s of "
                      f"{float(max_total_sec):.0f}s")
            campaigns.expire_campaign(campaign_id, reason)
            return {"action": "expired", "reason": reason, "elapsed_sec": elapsed}

    runs = run_service or _runs()
    candidates = state.get("candidates") or []
    active = next((c for c in candidates if c["status"] == "running" and c.get("run_id")), None)
    if active:
        try:
            run_state = runs.get_run(active["run_id"])
        except runs.RunNotFound:
            campaigns.observe_candidate(campaign_id, active["candidate_id"], {}, valid=False,
                                        run_id=active["run_id"], failure_class="run_missing")
            return {"action": "observed", "valid": False, "failure_class": "run_missing"}
        if run_state.get("status") == "awaiting_approval":
            if status == "paused":
                return {"action": "paused", "run_id": active["run_id"]}
            # Recover a proposal that was saved before approval (crash window).
            runs.approve(active["run_id"])
            return {"action": "approved", "run_id": active["run_id"]}
        if run_state.get("status") in TERMINAL_RUN_STATUSES:
            resolve = getattr(runs, "candidate_result", None)
            return _observe(campaign_id, active, resolve(run_state) if resolve else run_state, runs)
        return {"action": "waiting", "run_id": active["run_id"], "run_status": run_state.get("status")}

    if status == "paused":
        return {"action": "paused"}

    proposed = next((c for c in candidates if c["status"] == "proposed"), None)
    if proposed is None:
        run_candidates = [c for c in candidates if c["status"] != "skipped"]
        skipped = len(candidates) - len(run_candidates)
        budget = state["manifest"]["budget"]
        infeasible_limit = int(budget.get("max_infeasible")
                               or max(20, budget["max_runs"] * 10))
        if skipped >= infeasible_limit:
            feasibility_state = state.get("feasibility") or {}
            reason = ("No feasible candidate region: "
                      + str(feasibility_state.get("last_reason")
                            or "all proposals were rejected"))
            return _fail_no_feasible(campaign_id, reason)
        if len(run_candidates) >= budget["max_runs"]:
            campaigns.complete_campaign(campaign_id, "Run budget exhausted.")
            return {"action": "completed"}
        remaining = budget["max_runs"] - len(run_candidates)
        autonomy = state["manifest"].get("autonomy") or {}
        # The runner waits for the agent's next candidate. If the agent does
        # not answer, pause rather than substitute a candidate of its own.
        timeout = float(autonomy.get("agent_wait_timeout_sec") or 1800)
        now = time.time()
        since = state.get("agent_wait_since")
        if not since:
            campaigns.record_agent_wait(campaign_id, now)
            if not (state.get("counters") or {}).get("runs_started"):
                _notify_decision(campaign_id, state)
            return {"action": "waiting_for_agent", "remaining_runs": remaining,
                    "timeout_sec": timeout}
        waited = max(0.0, now - float(since))
        if waited >= timeout:
            campaigns.pause_agent_wait_timeout(campaign_id, waited, timeout)
            _notify_decision(campaign_id, campaigns.get_campaign(campaign_id),
                             reason="agent_wait_timeout")
            return {"action": "paused", "reason": "agent_wait_timeout",
                    "waited_sec": round(waited, 1), "timeout_sec": timeout}
        return {"action": "waiting_for_agent", "remaining_runs": remaining,
                "waited_sec": round(waited, 1), "timeout_sec": timeout}

    missing = missing_capabilities(state)
    if missing:
        return {"action": "blocked", "reason": "Missing device capabilities: " + ", ".join(missing)}

    try:
        process = processes.for_manifest(state["manifest"])
    except ValueError as exc:
        campaigns.observe_candidate(campaign_id, proposed["candidate_id"], {}, valid=False,
                                    failure_class="compile_error")
        campaigns.fail_campaign(campaign_id, f"Could not compile candidate: {exc}")
        return {"action": "failed", "error": str(exc)}

    if run_service is None:
        try:
            from services import observation_service
            health = observation_service.preflight(
                (state["manifest"].get("template") or {}).get("cam_id") or "cam2"
            )
            if health.get("overall") == "blocked":
                return {"action": "blocked",
                        "reason": "Observation blocked: " + "; ".join(health.get("reasons") or [])}
        except Exception as exc:
            print(f"[Campaign {campaign_id}] Observation preflight failed: {exc}")

        try:
            assessment = process.feasibility(state["manifest"], proposed)
            if assessment.status == "infeasible":
                campaigns.skip_candidate(
                    campaign_id, proposed["candidate_id"],
                    reason="; ".join(assessment.reasons) or "candidate is infeasible",
                    predicted=assessment.predicted,
                )
                return {"action": "skipped", "reason": "; ".join(assessment.reasons)}
        except Exception as exc:
            print(f"[Campaign {campaign_id}] Feasibility preflight failed: {exc}")

    latest = runs.get_latest_run()
    if latest and latest.get("status") in PENDING_RUN_STATUSES:
        plan = latest.get("plan") or {}
        if (latest.get("campaign_id") == campaign_id
                and latest.get("candidate_id") == proposed["candidate_id"]):
            try:
                runs.approve(latest["run_id"])
                campaigns.mark_candidate_running(campaign_id, proposed["candidate_id"], latest["run_id"])
                return {"action": "adopted", "run_id": latest["run_id"]}
            except Exception as exc:  # noqa: BLE001 - report, keep the campaign inspectable
                campaigns.observe_candidate(campaign_id, proposed["candidate_id"], {}, valid=False,
                                            run_id=latest["run_id"], failure_class="approval_failed")
                return {"action": "candidate_failed", "error": str(exc)}
        return {"action": "blocked", "reason": "The experiment executor is busy with another run.",
                "run_id": latest.get("run_id")}

    try:
        cfg = process.compile(state["manifest"], state, proposed)
    except Exception as exc:  # noqa: BLE001 - a broken template is a campaign-level error
        campaigns.observe_candidate(campaign_id, proposed["candidate_id"], {}, valid=False,
                                    failure_class="compile_error")
        campaigns.fail_campaign(campaign_id, f"Could not compile candidate: {exc}")
        return {"action": "failed", "error": str(exc)}

    try:
        start_candidate = getattr(runs, "start_candidate", None)
        if start_candidate is not None:
            run_state = start_candidate(cfg)          # protocol run (production)
        else:
            run_state = runs.propose_spec(cfg)        # simulator / test seam
            run_state = runs.approve(run_state["run_id"])
    except runs.RunConflict as exc:
        return {"action": "blocked", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - preflight/hardware/plan error, one candidate consumed
        campaigns.observe_candidate(campaign_id, proposed["candidate_id"], {}, valid=False,
                                    failure_class="preflight_error")
        return {"action": "candidate_failed", "error": str(exc)}

    campaigns.mark_candidate_running(campaign_id, proposed["candidate_id"], run_state["run_id"])
    return {"action": "started", "run_id": run_state["run_id"]}


def _loop(poll_sec):
    while True:
        try:
            for item in (campaigns.list_campaigns("running", 200)
                         + campaigns.list_campaigns("paused", 200)):
                step_campaign(item["campaign_id"])
        except Exception as exc:  # noqa: BLE001 - the scheduler must survive one bad campaign
            print(f"[Campaign scheduler] {exc}")
        time.sleep(poll_sec)


def start_scheduler(poll_sec=None):
    """Start the single campaign scheduler thread (idempotent)."""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None and _scheduler.is_alive():
            return False
        poll_sec = float(poll_sec if poll_sec is not None
                         else os.getenv("LAB_OS_CAMPAIGN_POLL_SEC", "2"))
        _scheduler = Thread(target=_loop, args=(poll_sec,), daemon=True, name="campaign-scheduler")
        _scheduler.start()
        return True
