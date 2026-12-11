"""Spec executor: worker thread, observer, attempt review and analysis."""

import csv
import json
from pathlib import Path
from statistics import median
from threading import Event, Thread
from time import time

from models import ExperimentBatchDB
from automation import controller as temperature
from automation.control import runtime as temperature_runtime
from automation.runs import store
from services.steady_state_analysis import STEADY_STATE_CRITERIA, evaluate_steady_state

TARGET_TOLERANCE_C = 1.0
_lock = store.lock
_cancel_events = {}


def _now():
    return store.now()


def _output(state="unknown", voltage=None, current=None, observed_at=None):
    return store.output(state, voltage, current, observed_at)


def _session_factory():
    # The service owns the configured session factory (tests patch it there).
    from automation.runs import service
    return service.SessionLocal


def _update(run_id, event=None, **updates):
    return store.update(run_id, _session_factory(), event=event, **updates)


def get_run(run_id):
    with _session_factory()() as db:
        return store.find(db, run_id).state


def _sample_file(run_id):
    return Path(temperature_runtime.DATA_DIR) / run_id / "samples.csv"


def _batch_id(db):
    return store.batch_id(db, temperature_runtime.DATA_DIR)


def _find(db, run_id):
    return store.find(db, run_id)


def _change(row, event=None, **updates):
    return store.change(row, event=event, **updates)


def event_for(run_id):
    return _cancel_events.get(run_id)


def start(run_id, plan):
    cancel_event = Event()
    _cancel_events[run_id] = cancel_event
    try:
        Thread(target=_start_worker, args=(run_id, plan, cancel_event), daemon=True).start()
    except Exception as exc:
        _RunObserver(run_id, plan, cancel_event).finished(None, None, str(exc))
    return cancel_event


def _spec(plan):
    if "spec" in plan:
        return plan["spec"]
    return {
        "name": "Steady-state heat loss at 40 °C",
        "cam_id": plan["cam_id"], "channel": plan["channel"],
        "profile_name": plan.get("profile_name"),
        "sample_sec": plan.get("sample_sec", 10.0),
        "safety": {"max_temp_c": plan["max_temp_c"], "max_power_w": plan["max_power_w"],
                   "max_voltage_v": plan["voltage_limit_v"], "max_current_a": plan["current_limit_a"]},
        "steps": [
            {"type": "wait", "title": "Unpowered baseline", "duration_sec": plan["baseline_sec"]},
            {"type": "ramp_temp", "target_c": plan["target_c"], "duration_sec": plan["ramp_sec"]},
            {"type": "hold_temp", "target_c": plan["target_c"], "duration_sec": plan["hold_sec"]},
            {"type": "cool", "title": "Unpowered cooling", "duration_sec": plan["cool_sec"]},
        ],
    }


def _analysis(run_id, plan, summary):
    with _sample_file(run_id).open(encoding="utf-8", newline="") as f:
        samples = [
            {"phase": row["step_type"], "step_index": int(row.get("step_index") or 0), "elapsed_sec": float(row["elapsed_s"]),
             "temp_c": float(row["temp_c"]), "power_w": float(row["power_w"]),
             "valid": row["valid_temperature"] == "1"}
            for row in csv.DictReader(f)
        ]
    # Use stable unpowered samples preceding the ramp, rather than a warmer
    # reading obtained during the initial electrical probe.
    baseline = []
    for row in samples:
        if row["phase"] != "wait":
            break
        if row["valid"]:
            baseline.append(row)
    ambient = None
    if (len(baseline) >= 5 and baseline[-1]["elapsed_sec"] - baseline[0]["elapsed_sec"] >= 30
            and all(abs(row["power_w"]) <= 0.05 for row in baseline)):
        readings = [row["temp_c"] for row in baseline]
        if max(readings) - min(readings) <= 1.0:
            ambient = median(readings)
    if "spec" in plan:
        if plan["criterion"] == "steps_completed":
            missed = []
            details = []
            records = summary.get("steps", [])
            for index, (step, record) in enumerate(zip(plan["spec"]["steps"], records), 1):
                if record.get("end_condition") == "time_limit":
                    missed.append(index)
                    details.append(f"step {index} hit its time limit")
                    continue
                if step.get("type") in ("ramp_temp", "hold_temp"):
                    target = step.get("target_c")
                    reached = record.get("temp_end")
                    if target is None or reached is None or float(reached) < float(target) - TARGET_TOLERANCE_C:
                        missed.append(index)
                        if reached is None:
                            details.append(f"step {index} ended without a valid temperature (target {target} °C)")
                        else:
                            details.append(f"step {index} ended at {float(reached):.1f} °C, target {float(target):.1f} °C")
            if missed:
                reason = "Target temperature not reached: " + "; ".join(details) + "."
            else:
                reason = "All approved steps completed."
            hold_end = None
            for record in records:
                if (record.get("type") in ("ramp_temp", "hold_temp")
                        and record.get("temp_end") is not None):
                    hold_end = float(record["temp_end"])
            metrics = ({"hold_end_temp_c": round(hold_end, 3)}
                       if hold_end is not None else {})
            return {"met": not missed, "reason": reason, "metrics": metrics, "steps": records}
        holds = []
        for index, step in enumerate(plan["spec"]["steps"], 1):
            if step["type"] == "hold_temp":
                window = [s for s in samples if s["step_index"] == index]
                holds.append({"step": index, "target_c": step["target_c"],
                              **evaluate_steady_state(window, step["target_c"], ambient)})
        met = all(hold["steady"] for hold in holds)
        metrics = {}
        if holds and holds[-1].get("mean_temp_c") is not None:
            metrics["hold_end_temp_c"] = holds[-1]["mean_temp_c"]
        return {"met": met, "steady": met, "holds": holds, "metrics": metrics,
                "criteria": STEADY_STATE_CRITERIA,
                "reason": "All temperature holds met the criteria." if met else
                          next(h["reason"] for h in holds if not h["steady"])}
    outcome = evaluate_steady_state(samples, plan["target_c"], ambient)
    if summary.get("final_temp") is not None:
        outcome["metrics"]["hold_end_temp_c"] = summary["final_temp"]
    outcome["metrics"]["baseline_temp_c"] = ambient
    outcome["metrics"]["controller_peak_temp_c"] = summary.get("max_temp")
    outcome["metrics"]["peak_measured_power_w"] = max((row["power_w"] for row in samples), default=None)
    outcome["metrics"]["probe_resistance_ohm"] = summary.get("probe_r")
    for step in summary.get("steps", ()):
        outcome["metrics"][f"actual_{step['type']}_sec"] = step["duration_sec"]
    return outcome


class _RunObserver:
    def __init__(self, run_id, plan, cancel_event):
        self.run_id = run_id
        state = get_run(run_id)
        self.batch_id = state.get("batch_id", run_id)
        self.deadline = state.get("deadline")
        self.review = None
        self.plan = plan
        self.device_id = plan["device_id"]
        # Measured-power trip; a spec plan trips at its drive cap.
        self.max_power_w = plan.get("trip_power_w", plan["max_power_w"])
        self.expected_resistance_ohm = plan["expected_resistance_ohm"]
        self.cancel_event = cancel_event
        self.startup_output = None
        # The Lab OS monitor is the sole writer of plan/chart rows and
        # snapshots. The controller's samples.csv below it is the analysis
        # source for step timing and valid-temperature flags.

    def started(self, csv_path):
        _update(self.run_id, data_url=f"/api/experiment-runs/{self.run_id}/samples.csv")

    def phase(self, phase):
        _update(self.run_id, phase=phase)

    def sample(self, row, on, valid):
        now = _now()
        voltage, current = row["v_meas"], row["i_meas"]
        _update(self.run_id, latest={"elapsed_sec": row["elapsed"], "temp_c": row["temp"] if valid else None,
                                    "power_w": row["power"], "voltage_v": voltage, "current_a": current,
                                    "phase": row["step_type"], "observed_at": now, "valid": valid},
                output=_output("on" if on or abs(voltage) > 0.1 or abs(current) > 0.01 else "off",
                               voltage, current, now))

    def finished(self, summary, readback, error=None):
        final_status = None
        final_campaign_id = None
        final_reason = None
        try:
            stop_reason = (summary or {}).get("stop_reason") or error or "Experiment stopped without a result"
            outcome = None
            if stop_reason == "completed":
                _update(self.run_id, phase="finalizing")
                try:
                    outcome = _analysis(self.batch_id, self.plan, summary)
                except Exception as exc:
                    stop_reason = f"Could not analyze the samples: {exc}"
            witnessed = bool(readback and readback["state"] == "off")
            if stop_reason == "stopped by user" or (self.cancel_event.is_set() and "cancelled" in stop_reason):
                status, reason = "cancelled", "The operator cancelled the run."
            elif outcome and outcome.get("met", outcome.get("steady")) and witnessed:
                status, reason = "succeeded", outcome["reason"]
            else:
                status, reason = "incomplete", outcome["reason"] if outcome else stop_reason
            if not witnessed:
                if outcome and outcome.get("met", outcome.get("steady")):
                    outcome = {**outcome, "steady": False, "mean_power_w": None, "loss_w_per_k": None}
                    reason = "The samples met the steady-state criteria."
                reason += " DC output OFF could not be confirmed."
            reading = {**readback, "observed_at": _now()} if readback and readback["state"] != "unknown" else _output()
            with _lock:
                state = get_run(self.run_id)
                attempts = state.get("attempts", []) + [{"batch_id": self.batch_id, "reason": reason,
                            "outcome": outcome, "output": reading, "spec": self.plan.get("spec"),
                            "has_samples": _sample_file(self.batch_id).is_file(), "adjustment": state.get("adjustment")}]
                if self.cancel_event.is_set():
                    status, reason = "cancelled", "The operator cancelled the run."
                if (status == "incomplete" and witnessed and stop_reason == "completed"
                        and outcome and outcome.get("holds") and not outcome.get("met")
                        and len(attempts) < self.plan.get("max_attempts", 1)
                        and time() < self.deadline):
                    self.review = {"batch_id": self.batch_id, "attempts": attempts, "reason": reason}
                    _update(self.run_id, phase="reviewing", attempts=attempts, reason=reason, output=reading)
                else:
                    final_state = _update(self.run_id, status=status, phase="finished", attempts=attempts,
                                          outcome=outcome, reason=reason, output=reading,
                                          event=("finished", {"status": status, "reason": reason}))
                    final_status = final_state["status"]
                    final_campaign_id = (final_state.get("campaign_id")
                                         or final_state.get("plan", {}).get("campaign_id"))
                    final_reason = final_state.get("reason")
        finally:
            if self.review is None:
                if final_campaign_id:
                    try:
                        from automation import campaigns as campaign_service
                        campaign_service.finish_manual_run(
                            final_campaign_id, self.batch_id, final_status,
                            summary=summary, outcome=outcome, reason=final_reason,
                        )
                    except Exception as exc:
                        print(f"[Experiment run {self.run_id}] Could not close campaign: {exc}")
                with _lock:
                    _cancel_events.pop(self.run_id, None)
                if final_status:
                    silent = bool(self.plan.get("agent_silent"))
                    payload = {
                        "run_id": self.run_id, "kind": "spec",
                        "event": "finished", "status": final_status,
                        "reason": final_reason, "needs_agent": not silent,
                    }
                    from services.agent_notify import emit_run_event
                    emit_run_event(self.plan.get("session_id"), payload, notify=not silent)

    def after_release(self):
        if self.review is None:
            return
        try:
            if self.cancel_event.is_set():
                raise ValueError("Review cancelled.")
            response = _review_attempt(self.plan, self.review, self.deadline, run_id=self.run_id)
            with _lock, _session_factory()() as db:
                state = get_run(self.run_id)
                if self.cancel_event.is_set() or state["phase"] != "reviewing":
                    raise ValueError("Review interrupted or cancelled.")
                extension = response.get("extend_hold_sec")
                reason = str(response.get("reason") or "").strip()
                if type(extension) is not int or extension <= 0 or not reason:
                    raise ValueError(reason or "Planner stopped after reviewing the evidence.")
                plan = json.loads(json.dumps(self.plan))
                steps = plan["spec"]["steps"]
                for hold in self.review["attempts"][-1]["outcome"]["holds"]:
                    if not hold["steady"]:
                        step = steps[hold["step"] - 1]
                        step["until"] = {**step["until"], "max_sec": step["until"]["max_sec"] + extension}
                        step.pop("duration_sec", None)
                        if step["until"]["max_sec"] > 7200:
                            raise ValueError("Proposed hold exceeds the controller time limit.")
                plan["planned_sec"] = sum(step["until"]["max_sec"] for step in steps)
                if time() + plan["planned_sec"] > self.deadline:
                    raise ValueError("Insufficient approved time for the proposed adjustment.")
                batch_id = _batch_id(db)
                db.add(ExperimentBatchDB(batch_id=batch_id, run_id=self.run_id))
                _change(_find(db, self.run_id), phase="preflight", batch_id=batch_id, data_url=None, latest=None,
                        adjustment=reason, current_spec=plan["spec"], reason=None)
                db.commit()
            _start_worker(self.run_id, plan, self.cancel_event)
        except Exception as exc:
            with _lock:
                cancelled = self.cancel_event.is_set()
                final_state = _update(self.run_id, status="cancelled" if cancelled else "incomplete", phase="finished",
                                      reason="The operator cancelled the run." if cancelled else self.review["reason"] + " Review: " + str(exc),
                                      outcome=self.review["attempts"][-1]["outcome"])
                campaign_id = (final_state.get("campaign_id")
                               or final_state.get("plan", {}).get("campaign_id"))
                if campaign_id:
                    try:
                        from automation import campaigns as campaign_service
                        campaign_service.finish_manual_run(
                            campaign_id, self.batch_id, final_state["status"],
                            outcome=self.review["attempts"][-1]["outcome"],
                            reason=final_state.get("reason"),
                        )
                    except Exception as campaign_error:
                        print(f"[Experiment run {self.run_id}] Could not close campaign: {campaign_error}")
                _cancel_events.pop(self.run_id, None)


REVIEW_TIMEOUT_SEC = 90


def _review_attempt(plan, review, deadline, run_id=None):
    """Ask the agent service to review a failed attempt through the event queue.

    No consumer, a timeout or an error answer all mean "stop" (the caller
    records the run as incomplete with this reason).
    """
    from services import agent_events

    evidence = {"attempt_count": len(review["attempts"]), "last_attempt": review["attempts"][-1]}
    payload = {"run_id": run_id, "plan": plan, "evidence": evidence,
               "remaining_sec": max(0, int(deadline - time()))}
    response = agent_events.request(
        "attempt_review", payload,
        timeout=min(REVIEW_TIMEOUT_SEC, max(1, deadline - time())),
        session_id=plan.get("session_id"),
    )
    if response is None:
        raise ValueError("No agent reviewer answered in time.")
    if response.get("error"):
        raise ValueError(str(response["error"]))
    return response


def _start_worker(run_id, plan, cancel_event):
    observer = _RunObserver(run_id, plan, cancel_event)
    try:
        if cancel_event.is_set():
            observer.finished(None, None, "Experiment cancelled before preflight")
            return
        _update(run_id, status="running", phase="preflight")
        temperature.start_spec(_spec(plan), observer=observer)
    except Exception as exc:
        try:
            observer.finished(None, observer.startup_output, str(exc))
        except Exception as persistence_error:
            print(f"[Experiment run {run_id}] Could not save failure: {persistence_error}")

