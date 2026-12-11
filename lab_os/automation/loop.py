"""Autonomous multi-round heat/cool orchestrator (agent-owned).

The loop owns planning and sequencing only. Everything physical or Lab OS
owned (cameras, VLM reads, telemetry, output, notifications) arrives through
the injected ``LoopIo`` interface, so this module is independent of
``services`` and testable with a fake.
"""

import datetime
import threading
import time
import traceback

from automation import loop_plan, loop_runs

EXIT_STATUS = {
    "completed": "succeeded",
    "stopped": "cancelled",
    "end_at": "incomplete",
    "anomaly": "incomplete",
    "error": "failed",
}
EXIT_REASON = {
    "completed": "Autonomous loop completed.",
    "stopped": "Stopped by the operator.",
    "end_at": "Reached the configured end time.",
    "anomaly": "Stopped after a temperature anomaly.",
    "error": "The autonomous loop failed.",
}
CAMPAIGN_STATUS = {"succeeded": "completed", "cancelled": "stopped", "failed": "failed"}


class LoopRunner:
    def __init__(self, io, plan, run_id=None, campaign_id=None):
        self.io = io
        self.plan = plan
        self.state = io.state
        self.run_id = run_id
        self.campaign_id = campaign_id
        self.exit_reason = None
        self.error_message = None
        self._anomaly_stop = False

    # ---- run record -----------------------------------------------------
    def _emit_event(self, event_type, detail=None):
        detail = dict(detail or {})
        if self.run_id:
            try:
                loop_runs.record_event(self.run_id, event_type, detail)
            except Exception as exc:  # noqa: BLE001 - never disturb the loop
                print(f"[Autonomous] Could not record run event: {exc}")
        silent = bool(self.plan.get("agent_silent"))
        payload = {
            "run_id": self.run_id,
            "kind": "autonomous_loop",
            "event": event_type,
            "needs_agent": not silent and event_type in ("awaiting_operator", "finished", "failed"),
            **detail,
        }
        handled = False
        session_id = self.plan.get("session_id") or self.state.get("session_id")
        if not silent and event_type in ("awaiting_operator", "finished", "failed") and session_id:
            try:
                from services.agent_notify import notify_run_event
                handled = notify_run_event(session_id, payload)
            except Exception as exc:  # noqa: BLE001 - UI fallback still works
                print(f"[Autonomous] Agent supervisor notification failed: {exc}")
        try:
            self.io.broadcast("run_event", {**payload, "supervisor": handled})
        except Exception as exc:  # noqa: BLE001 - a UI event never stops the loop
            print(f"[Autonomous] Could not broadcast run event: {exc}")

    def _record(self, **updates):
        if not self.run_id:
            return
        try:
            loop_runs.update_loop_run(self.run_id, **updates)
        except Exception as exc:  # noqa: BLE001 - never disturb the loop
            print(f"[Autonomous] Could not record run state: {exc}")

    def _record_finish(self, status, reason):
        if not self.run_id:
            return
        outcome = {
            "rounds_done": int(self.state.get("rounds_done") or 0),
            "total_rounds": int(self.state.get("total_rounds") or 0),
            "final_temp_c": self.state.get("current_temp"),
            "exit_reason": self.exit_reason,
            "metrics": {
                "rounds_done": float(self.state.get("rounds_done") or 0),
                "total_rounds": float(self.state.get("total_rounds") or 0),
            },
        }
        if self.state.get("current_temp") is not None:
            outcome["metrics"]["final_temp_c"] = float(self.state["current_temp"])
        try:
            loop_runs.finish_loop_run(self.run_id, status, reason,
                                      outcome=outcome, exit_reason=self.exit_reason)
        except Exception as exc:  # noqa: BLE001
            print(f"[Autonomous] Could not finish run record: {exc}")

    def _close_campaign(self, status, reason):
        if not self.campaign_id:
            return
        try:
            from automation import campaigns
            campaigns.close_manual_campaign(
                self.campaign_id, CAMPAIGN_STATUS.get(status, "stopped"), reason=reason,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[Autonomous] Could not close campaign: {exc}")

    # ---- helpers --------------------------------------------------------
    def _end_reached(self, end_at):
        if not end_at:
            return False
        return loop_plan.clock_reached(end_at)

    def _stop(self):
        return self.io.stop_event.is_set()

    # ---- phases ---------------------------------------------------------
    def _rest_phase(self, cam_id, cond, probe_interval, end_at=None):
        start = time.time()
        history = []
        if cond is None:
            return
        needs_temp = any(k in cond for k in ("temp_below", "temp_above", "temp_stable"))

        sleep_sec = 1.0 if ("start_at" in cond and not needs_temp) else probe_interval
        print(f"[Autonomous] REST start, waiting for condition: {cond}")
        last_log = 0
        while not self._stop():
            if self._end_reached(end_at):
                print(f"[Autonomous] End time {end_at} reached, stopping loop")
                self.exit_reason = "end_at"
                self.io.stop_event.set()
                return
            if needs_temp:
                temp = self.io.read_temperature(
                    cam_id, probe_interval=probe_interval, record_probe=True,
                )
                self.state["current_temp"] = temp
                if temp is not None:
                    history.append(temp)
                    history = history[-20:]
                if time.time() - last_log >= 5:
                    print(f"[Autonomous] REST probing cam={cam_id} temp={temp} recent={history[-3:]}")
                    last_log = time.time()
            if loop_plan.cond_met(cond, history, time.time() - start):
                print("[Autonomous] REST start condition met, entering next round")
                return
            time.sleep(sleep_sec)

    def _run_heat_cool_round(self, cam_id, round_cfg, batch_id, sample_interval,
                             plan_id, hardware, channel, voltage, current, end_at=None):
        heat_cfg = round_cfg.get("heat") or {}
        cool_cfg = round_cfg.get("cool") or {}
        anomaly_below = round_cfg.get("anomaly_below")

        heat_sec = loop_plan.phase_sec(heat_cfg)
        cool_sec = loop_plan.phase_sec(cool_cfg)
        heat_mode = heat_cfg.get("mode", "time")
        cool_mode = cool_cfg.get("mode", "time")
        heat_target = heat_cfg.get("target")
        cool_target = cool_cfg.get("target")
        heat_max = heat_cfg.get("max_sec", heat_sec)
        cool_max = cool_cfg.get("max_sec", cool_sec)

        needs_sync_temp = (heat_mode == "temp" or cool_mode == "temp"
                           or anomaly_below is not None)

        self.io.hardware_on(hardware, channel, voltage, current)
        history = []
        temp = None
        loop_start = time.time()
        step = 0
        in_heat = True
        cool_start_elapsed = 0
        elapsed = 0

        try:
            while not self._stop():
                if self._end_reached(end_at):
                    print(f"[Autonomous] End time {end_at} reached, stopping loop")
                    self.exit_reason = "end_at"
                    self.io.stop_event.set()
                    break
                elapsed = step * sample_interval
                self.state["phase"] = "heat" if in_heat else "cool"

                if needs_sync_temp:
                    temp = self.io.read_temperature(cam_id)
                    self.state["current_temp"] = temp
                    if temp is not None:
                        history.append(temp)
                        history = history[-20:]
                else:
                    self.state["current_temp"] = None

                try:
                    sample_time = datetime.datetime.now()
                    current_volt, current_curr = self.io.read_output(channel)
                    self.io.record_sample(
                        plan_id, cam_id, batch_id, elapsed, heat_sec, cool_sec,
                        current_volt, current_curr, sample_time,
                    )
                except Exception as exc:  # noqa: BLE001 - telemetry is best-effort
                    print(f"[Autonomous] Telemetry write failed: {exc}")

                phase_label = "HEAT" if in_heat else "COOL"
                print(f"[Autonomous] {phase_label} sample cam={cam_id} temp={temp} elapsed={elapsed:.1f}s")

                if in_heat:
                    if heat_mode == "time":
                        heat_done = elapsed >= heat_sec
                    else:
                        heat_done = (loop_plan.triggered(history, heat_target, "above")
                                     or elapsed >= heat_max)
                    if heat_done:
                        in_heat = False
                        cool_start_elapsed = elapsed
                        self.io.hardware_off()
                else:
                    if anomaly_below is not None and temp is not None and temp < anomaly_below:
                        self._raise_anomaly(
                            f"During cooling, temperature dropped to {temp}°C, "
                            f"below the safety floor {anomaly_below}°C"
                        )
                        if self.io.resume_action == "stop" or self._anomaly_stop:
                            self.exit_reason = self.exit_reason or "anomaly"
                            break

                    if cool_mode == "time":
                        cool_done = (elapsed - cool_start_elapsed) >= cool_sec
                    else:
                        cool_done = (loop_plan.triggered(history, cool_target, "below")
                                     or (elapsed - cool_start_elapsed) >= cool_max)
                    if cool_done:
                        break

                if elapsed >= heat_sec + cool_sec:
                    break

                step += 1
                target = loop_start + step * sample_interval
                wait = target - time.time()
                if wait > 0:
                    self.io.stop_event.wait(timeout=wait)
        finally:
            self.io.hardware_off()

        return elapsed

    def _vlm_only_session(self, cam_id, round_cfg, batch_id, sample_interval,
                          plan_id, end_at=None):
        history = []
        session_start = time.time()
        step = 0
        stop_cond = round_cfg.get("stop_condition") or {}

        if not any(k in stop_cond for k in
                   ("temp_below", "temp_above", "temp_stable", "duration_sec", "rest_after_prev_sec")):
            print(f"[Autonomous] Missing valid stop_condition for this round (got {stop_cond!r}), defaulting to stop after 300s")
            stop_cond = {"duration_sec": 300}

        needs_sync_temp = any(k in stop_cond for k in ("temp_below", "temp_above"))
        temp = None

        while not self._stop():
            if self._end_reached(end_at):
                print(f"[Autonomous] End time {end_at} reached, stopping loop")
                self.exit_reason = "end_at"
                self.io.stop_event.set()
                break

            elapsed = step * sample_interval

            if needs_sync_temp:
                temp = self.io.read_temperature(cam_id)
                self.state["current_temp"] = temp
                if temp is not None:
                    history.append(temp)
                    history = history[-20:]
            else:
                self.state["current_temp"] = None

            try:
                self.io.record_sample(
                    plan_id, cam_id, batch_id, elapsed, None, None, 0.0, 0.0, None,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[Autonomous] Telemetry write failed: {exc}")

            print(f"[Autonomous] VLM sample cam={cam_id} temp={temp} elapsed={elapsed:.1f}s")

            if stop_cond and loop_plan.cond_met(stop_cond, history, elapsed):
                return elapsed

            step += 1
            target = session_start + step * sample_interval
            wait = target - time.time()
            if wait > 0:
                self.io.stop_event.wait(timeout=wait)
        return step * sample_interval

    def _raise_anomaly(self, message):
        self.state["phase"] = "awaiting_operator"
        self.state["anomaly_message"] = message
        self._record(
            phase="awaiting_operator",
            latest={
                "round": self.state.get("current_round"),
                "total_rounds": self.state.get("total_rounds"),
                "phase": "awaiting_operator",
                "anomaly_message": message,
                "batch_id": self.state.get("batch_id"),
            },
            reason=message,
        )
        self.io.notify()
        self._emit_event("awaiting_operator", {
            "message": message,
            "round": self.state.get("current_round"),
            "total_rounds": self.state.get("total_rounds"),
            "current_temp_c": self.state.get("current_temp"),
            "batch_id": self.state.get("batch_id"),
        })
        print(f"[Autonomous] Paused on exception: {message}, waiting for the agent/operator")
        deadline = time.monotonic() + 3600
        while time.monotonic() < deadline:
            if self.io.stop_event.is_set():
                break
            if self.io.pause_event.wait(timeout=1.0):
                break
        self.io.pause_event.clear()
        if not self._stop():
            self.state["phase"] = "running"
            self._record(phase="running")

    # ---- main loop ------------------------------------------------------
    def run(self):
        rounds = self.plan.get("rounds") or []
        plan_id = self.plan.get("plan_id", "")
        hardware = self.plan.get("hardware", "vlm_only")
        sample_interval = self.plan.get("sample_interval_sec", 60.0)
        probe_interval = self.plan.get("probe_interval_sec")
        if probe_interval is None:
            probe_interval = 0
        channel = self.plan.get("channel", "CH1")
        voltage = self.plan.get("voltage", 5.0)
        current = self.plan.get("current", 1.0)
        end_at = self.plan.get("end_at")

        self.state["plan_id"] = plan_id
        self.state["total_rounds"] = len(rounds)
        self.state["hardware"] = hardware
        self.state["batch_id"] = None
        self.state["running"] = True
        self.io.begin_run(plan_id)
        self._emit_event("started", {"plan_id": plan_id, "rounds": len(rounds)})

        print(f"[Autonomous] Received round plan (total {len(rounds)} rounds): {self.plan}")

        try:
            plan_name = self.io.plan_name(plan_id)
            self.state["plan_name"] = plan_name

            unique_cams = set()
            for round_cfg in rounds:
                unique_cams.add(round_cfg.get("cam", "cam1"))
            self.io.open_cameras(unique_cams)
            self.io.wait_for_cameras(unique_cams)

            if hardware in ("dc", "laser", "both"):
                print(f"[Autonomous] Hardware status: {self.io.hardware_status(hardware, channel)}")
        except Exception as exc:  # noqa: BLE001 - no output has been turned on yet
            self.exit_reason = "error"
            self.error_message = str(exc)
            try:
                self.io.finish_run()
            except Exception:  # noqa: BLE001
                pass
            self._record_finish("failed", f"{EXIT_REASON['error']} {exc}")
            self._close_campaign("failed", str(exc))
            raise

        try:
            for i, round_cfg in enumerate(rounds):
                if self._stop():
                    self.exit_reason = self.exit_reason or "stopped"
                    break
                if self._end_reached(end_at):
                    print(f"[Autonomous] End time {end_at} reached, stopping loop")
                    self.exit_reason = "end_at"
                    break
                self.state["current_round"] = i + 1
                self.state["rounds_done"] = i
                cam_id = round_cfg.get("cam", "cam1")
                heat_cfg = round_cfg.get("heat")
                cool_cfg = round_cfg.get("cool")
                is_vlm_only = (heat_cfg is None and cool_cfg is None)

                self.io.set_run_config(
                    start_mode={"dc": "Start with DC", "laser": "Start with Laser",
                                "both": "Start with Both"}.get(hardware, "Start VLM Only"),
                    sample_interval=sample_interval,
                    heat_duration=loop_plan.phase_sec(heat_cfg),
                    cool_duration=loop_plan.phase_sec(cool_cfg),
                )
                batch_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                self.io.begin_batch(batch_id)
                self.state["batch_id"] = batch_id
                self.io.notify()
                batch_start = time.time()
                print(f"\n[Autonomous] Round {i + 1}/{len(rounds)}")
                self.io.broadcast("show_system_toast", {
                    "type": "info", "message": f"Round {i + 1}/{len(rounds)} started",
                })
                self._record(
                    phase="running", batch_id=batch_id,
                    latest={"round": i + 1, "total_rounds": len(rounds),
                            "phase": "running", "batch_id": batch_id},
                )

                if is_vlm_only:
                    self.state["phase"] = "sample"
                    print(f"[Autonomous] VLM sampling start, batch={batch_id}")
                    self._vlm_only_session(cam_id, round_cfg, batch_id, sample_interval,
                                           plan_id, end_at)
                else:
                    self.state["phase"] = "rest"
                    self._rest_phase(cam_id, round_cfg.get("start_condition"),
                                     probe_interval, end_at)
                    if self._stop():
                        self.exit_reason = self.exit_reason or "stopped"
                        break

                    print(f"[Autonomous] HEAT start, batch={batch_id}")
                    self._run_heat_cool_round(
                        cam_id, round_cfg, batch_id, sample_interval, plan_id,
                        hardware, channel, voltage, current, end_at,
                    )
                    if self._stop():
                        self.exit_reason = self.exit_reason or "stopped"
                        break

                self.io.wait_pending_workers()

                self.state["rounds_done"] = i + 1
                self._record(
                    latest={"round": i + 1, "total_rounds": len(rounds),
                            "phase": "round_done", "batch_id": batch_id},
                )
                print(f"[Autonomous] Round {i + 1}/{len(rounds)} complete")

            self.io.wait_pending_workers()

            if self.exit_reason is None:
                self.exit_reason = "completed"
                self.state["phase"] = "done"
                print("[Autonomous] All rounds completed")
                self.io.broadcast("show_system_toast", {
                    "type": "success", "message": "Autonomous loop experiment completed",
                })
        except Exception as exc:  # noqa: BLE001 - record the failure, then surface it
            self.exit_reason = "error"
            self.error_message = str(exc)
            traceback.print_exc()
            raise
        finally:
            try:
                self.io.hardware_off()
            except Exception as exc:  # noqa: BLE001 - the record must still be written
                print(f"[Autonomous] Hardware shutdown failed: {exc}")
            try:
                self.io.finish_run()
            except Exception as exc:  # noqa: BLE001
                print(f"[Autonomous] Could not finish run state: {exc}")
            reason = EXIT_REASON.get(self.exit_reason, "Autonomous loop stopped.")
            if self.exit_reason == "error" and self.error_message:
                reason = f"{reason} {self.error_message}"
            status = EXIT_STATUS.get(self.exit_reason, "incomplete")
            self._record_finish(status, reason)
            self._emit_event("finished", {
                "status": status, "reason": reason,
                "rounds_done": int(self.state.get("rounds_done") or 0),
                "total_rounds": int(self.state.get("total_rounds") or 0),
            })
            self._close_campaign(status, reason)


def _new_run_id():
    return "loop_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def start(io, plan, run_id=None, campaign_id=None):
    """Validate, record and start one loop. Returns the runner or None."""
    if io.state.get("running"):
        return None
    original = plan
    plan = loop_plan.normalize_loop_plan(original)
    for key in ("kind", "name", "campaign_id", "candidate_id",
                "candidate_parameters", "request_id", "session_id",
                "agent_silent", "parent_run_id"):
        if original.get(key) is not None:
            plan[key] = original[key]
    errors = loop_plan.validate_loop_plan(plan)
    if errors:
        raise ValueError(
            "plan_json structure has issues, please fix and retry:\n"
            + "\n".join(f"- {e}" for e in errors)
        )
    # Resolve silent fallbacks once, so the run record states the values that
    # actually drove the loop instead of hiding them in the executor.
    plan.setdefault("channel", "CH1")
    plan.setdefault("voltage", 5.0)
    plan.setdefault("current", 1.0)
    plan.setdefault("sample_interval_sec", 60.0)

    run_id = run_id or _new_run_id()
    # Device leases (Lab OS side); a fake IO without them runs unleased.
    claim = getattr(io, "claim_devices", None)
    lease = claim(plan, run_id) if claim else None
    try:
        runner = _launch(io, plan, run_id, campaign_id, lease)
    except BaseException:
        if lease:
            lease.release()
        raise
    return runner


def _launch(io, plan, run_id, campaign_id, lease):
    rounds = plan.get("rounds") or []
    record_plan = {
        **plan,
        "kind": "autonomous_loop",
        "name": plan.get("name") or (
            f"Loop {len(rounds)} round{'s' if len(rounds) != 1 else ''}"
            + (f" · {plan.get('plan_id')}" if plan.get("plan_id") else "")
        ),
    }
    try:
        loop_runs.start_loop_run(run_id, record_plan, campaign_id=campaign_id,
                                 candidate_id=plan.get("candidate_id"))
    except Exception as exc:  # noqa: BLE001 - recording must not block the loop
        print(f"[Autonomous] Could not create run record: {exc}")

    io.reset_run()
    runner = LoopRunner(io, plan, run_id=run_id, campaign_id=campaign_id)

    def run_and_release():
        try:
            runner.run()
        finally:
            lease.release()

    thread = threading.Thread(target=run_and_release if lease else runner.run, daemon=True,
                              name=f"autonomous-loop-{run_id}")
    io.attach_thread(thread)
    try:
        thread.start()
    except Exception as exc:
        io.finish_run()
        try:
            loop_runs.finish_loop_run(run_id, "failed", f"Could not start the loop thread: {exc}")
        except Exception:  # noqa: BLE001
            pass
        raise
    if lease:
        lease.watch(thread)
    return runner


def stop(io):
    io.stop_event.set()
    io.pause_event.set()
    io.state["running"] = False
    return True


def resume(io, action="continue"):
    io.resume(action)
    return True


def status(io):
    return dict(io.state)
