"""The step engine: the one closed-loop executor for heater experiments.

A run is a list of steps (``hold_power``, ``ramp_temp``, ``hold_temp``,
``cool``, ``wait``). Declarative specs (``automation.control.spec``) run here
as written; a target-temperature run (``automation.control.target``) is
compiled into ``ramp_temp`` + ``hold_temp`` and runs here too, with the
target-run report. Every tick uses ``automation.control.step_core``.

Step options used by compiled target runs (all optional for specs):

* ``start_c``: ramp start temperature (default: first control reading);
* ``catchup``: bounded catch-up slope when behind (default False);
* ``guard_margin_c``: overshoot guard at ``target_c + margin`` instead of
  ``setpoint + 2 °C``;
* ``end_at_sec``: end the step at this run time instead of ``until``;
* ``phase``: label for samples, status and CSV (default: the step type).

Run options: ``report`` ("target" for the target-run summary and CSV),
``initial_current_a`` (model-free start), ``passive_cool_sec`` (unpowered
wait after the steps, recorded by the monitor only), ``boundary_samples``
(default True: one sample at the end of each time-based step).
"""

from __future__ import annotations

import csv
import datetime
import json
import math
import os
import traceback

from automation.control import profiles as pr
from automation.control import reporting as rp
from automation.control import runtime as rt
from automation.control import step_core as core

TEMPERATURE_STEPS = ("ramp_temp", "hold_temp")

TARGET_CSV = [
    "timestamp", "elapsed_s", "phase", "temp_set_c", "temp_c", "temp_raw_c",
    "temp_control_c", "error_c", "v_set", "i_set", "v_meas", "i_meas",
    "power_w", "mode", "note",
]
SPEC_CSV = [
    "timestamp", "elapsed_s", "step_index", "step_type", "temp_set_c", "temp_c",
    "temp_raw_c", "temp_control_c", "error_c", "v_set", "i_set", "v_meas",
    "i_meas", "power_w", "mode",
]


def _now_stamp():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _step_budget(step):
    until = step.get("until") or {}
    if step.get("end_at_sec") is not None:
        return float(step["end_at_sec"])
    return float(until.get("max_sec") or step.get("duration_sec") or 300.0)


def run(cfg, observer=None, report=None):
    """Execute ``cfg["steps"]``; returns the summary (also written to disk).

    ``report`` is ``(build_summary, record_history)`` for target runs; specs
    use the spec summary.
    """
    rp._reset_supervision()
    target_report = cfg.get("report") == "target"
    channel = cfg["channel"]
    cam_id = cfg["cam_id"]
    steps = cfg["steps"]
    max_temp = cfg["max_temp_c"]
    max_current = cfg["max_current_a"]
    max_voltage = cfg["max_voltage_v"]
    max_power = cfg["max_power_w"]
    interval = cfg["sample_interval_sec"]
    ambient = float(cfg["ambient"])
    model_ambient = cfg.get("model_ambient")
    loss_ambient = ambient if model_ambient is None else float(model_ambient)
    probe_r = cfg.get("probe_r")
    tuning = cfg.get("control_tuning") or rt._resolve_control_tuning(
        cfg.get("strategy"), cfg.get("temp_filter_samples"), cfg.get("max_power_slew_w_per_s"),
    )
    strategy = tuning["strategy"]
    run_started_at = datetime.datetime.now()

    video_manager = rt.get_video_manager()
    if observer:
        run_id = getattr(observer, "batch_id", observer.run_id)
    else:
        run_id = run_started_at.strftime("%Y%m%d_%H%M%S")
    with rt._lock:
        rt._state["run_id"] = run_id
    run_dir = os.path.join(rt.DATA_DIR, run_id)
    os.makedirs(run_dir, exist_ok=True)
    csv_path = os.path.join(run_dir, "samples.csv")

    samples: list[dict] = []
    step_records: list[dict] = []
    reader = core.TemperatureReader(video_manager, cam_id, ambient, tuning["temp_filter_samples"])
    safety = core.SafetyMonitor(max_temp)
    shadow = core.ModelShadow(ambient, max_temp)
    i_prev = None
    last_command = float(cfg.get("initial_current_a") or 0.0)
    i_trim = 0.0
    v_last = 0.0
    v_meas = i_meas = power_w = 0.0
    last_control_elapsed = None
    power_over_count = 0
    stop_reason = "completed"
    stop_temp_raw = stop_elapsed_sec = None
    stop_sample = None
    start = control_loop_end = None
    cooling_actual_sec = 0.0
    monitor_plan = monitor_plan_id = monitor_batch = None
    monitor_started = False
    monitor_error = None
    live_logged = False

    warm = cfg.get("warm_model")
    if warm and warm.get("c_thermal_j_per_k") and warm.get("k_loss_w_per_k"):
        model = {
            "name": warm.get("name", "warm"),
            "c_thermal_j_per_k": warm["c_thermal_j_per_k"],
            "k_loss_w_per_k": warm["k_loss_w_per_k"],
            "r2": warm.get("fit_r2"),
        }
        print(f"[TempControl] warm-start model '{model['name']}': "
              f"C={model['c_thermal_j_per_k']:.2f} J/K k={model['k_loss_w_per_k']:.4f} W/K")
    else:
        model = None
        print("[TempControl] no prior model; learning the specimen live")
    feedforward_initial_profile = model["name"] if model else None
    # Anchor a live fit to the warm profile; without one the live fit may
    # initialise the feedforward model.
    feedforward_reference = dict(model) if model else None

    def update(**kw):
        with rt._lock:
            rt._state.update(kw)
            rt._state["last_update"] = datetime.datetime.now().isoformat(timespec="seconds")

    def write_row(row, note=""):
        if target_report:
            writer.writerow([
                _now_stamp(), row["elapsed"], row["phase"], row["temp_set"], row["temp"],
                row["temp_raw"], row["temp_control"], row["error"], row["v_set"],
                row["i_set"], row["v_meas"], row["i_meas"], row["power"], row["mode"], note,
            ])
        else:
            line = [
                _now_stamp(), row["elapsed"], row["step"], row["step_type"],
                row["temp_set"] if row["temp_set"] is not None else "",
                row["temp"], row["temp_raw"], row["temp_control"],
                row["error"] if row["error"] is not None else "",
                max_voltage, row["i_set"], row["v_meas"], row["i_meas"], row["power"], row["mode"],
            ]
            if observer:
                line.append(int(row["valid"]))
            writer.writerow(line)
        f.flush()

    def make_row(elapsed, idx, step, label, temp_set, temp, temp_raw, temp_control,
                 i_cmd, mode, valid):
        return {
            "elapsed": round(elapsed, 2),
            "phase": label,
            "step": idx + 1,
            "step_type": step["type"],
            "temp_set": round(temp_set, 3) if temp_set is not None else None,
            "temp": round(temp, 3),
            "temp_raw": round(temp_raw, 3),
            "temp_control": round(temp_control, 3),
            "error": round(temp_set - temp_control, 3) if temp_set is not None else None,
            "v_set": max_voltage,
            "i_set": round(i_cmd, 3),
            "v_meas": round(v_meas, 3),
            "i_meas": round(i_meas, 3),
            "power": round(power_w, 3),
            "mode": mode,
            "valid": valid,
        }

    ramp_starts = {}

    def setpoint(step, step_elapsed, temp_control):
        """``(temp_set, ramp args)`` for a temperature step, else ``(None, None)``."""
        if step["type"] not in TEMPERATURE_STEPS:
            return None, None
        target = float(step["target_c"])
        if step["type"] == "hold_temp":
            return target, {"phase": "hold", "start": target, "sec": 0.0}
        key = id(step)
        if key not in ramp_starts:
            ramp_starts[key] = (float(step["start_c"]) if step.get("start_c") is not None
                                else temp_control)
        t0 = ramp_starts[key]
        dur = max(1e-6, float(step["duration_sec"]))
        temp_set = t0 + (target - t0) * min(1.0, step_elapsed / dur)
        return temp_set, {"phase": "ramp", "start": t0, "sec": dur}

    f = open(csv_path, "w", newline="", encoding="utf-8")
    writer = csv.writer(f)
    header = list(TARGET_CSV if target_report else SPEC_CSV)
    if observer and not target_report:
        header.append("valid_temperature")
    writer.writerow(header)
    f.flush()

    try:
        if observer:
            observer.started(csv_path)
        update(strategy=strategy, control_tuning=tuning)

        # ---- Lab OS-owned observation/recording monitor ----
        # Every run is recorded. The monitor owns the plan/chart/snapshots on
        # its own fixed sample clock and is never the controller's input. If it
        # cannot start, fail before heating instead of heating unrecorded.
        try:
            monitor = rt.lab_os_client.start_monitor(
                cam_id=cam_id,
                plan_id=cfg.get("plan_id"),
                sample_sec=cfg.get("sample_sec", 10.0),
                heat_sec=cfg.get("heat_sec", 0.0),
                cool_sec=cfg.get("cool_sec", 0.0),
                start_mode=pr.AGENT_CONTROL_MODE,
            )
            monitor_plan = monitor["plan_name"]
            monitor_plan_id = monitor["plan_id"]
            monitor_batch = monitor.get("batch_id")
            monitor_started = True
            update(recording=True, monitor_plan=monitor_plan, monitor_plan_id=monitor_plan_id)
            print(f"[TempControl] Lab OS monitor started {monitor_batch}: "
                  f"plan='{monitor_plan}' ({monitor_plan_id}), sample={cfg.get('sample_sec', 10.0)}s")
        except Exception as exc:
            monitor_error = str(exc)
            raise RuntimeError(f"Lab OS monitor could not start: {exc}") from exc

        start = rt.time.time()
        next_tick = start
        deadline = start + sum(_step_budget(step) for step in steps) + 180.0
        if observer and getattr(observer, "deadline", None):
            deadline = min(deadline, observer.deadline)

        for idx, step in enumerate(steps):
            if rt._stop_event.is_set() or stop_reason != "completed":
                break
            if rt.time.time() >= deadline:
                stop_reason = "timeout"
                break
            step_type = step["type"]
            step_start = rt.time.time()
            step_temp_start = reader.last_good
            step_sample_start = len(samples)
            end_condition = "duration"
            window = []
            label = step.get("phase") or step_type
            if not target_report:
                update(phase=step_type, spec_step=step["title"], spec_step_index=idx + 1,
                       temp_set=None, error=None, i_cmd=None,
                       message=f"step {idx + 1}/{len(steps)}: {step['title']}")
                print(f"[Spec] step {idx + 1}/{len(steps)} {step_type} '{step['title']}'")
            if observer:
                observer.phase(step_type)

            # Apply an unpowered or fixed-power step's command at once, so the
            # previous step's power does not run into it for one read cycle.
            try:
                if step_type in ("cool", "wait"):
                    rt.power_ctrl.write_channel_params(channel, 0, 0, False)
                    i_prev = 0.0
                    last_command = 0.0
                elif step_type == "hold_power":
                    p0 = float(step["power_w"])
                    r0 = probe_r if (probe_r and probe_r > 0.05) else None
                    i0 = math.sqrt(p0 / r0) if r0 else p0 / 10.0
                    v_est = i0 * (r0 or 10.0)
                    i0 = rt._clamp(i0, 0.0, max_current)
                    if v_est > 0.5:
                        i0 = min(i0, max_power / v_est)
                    if not rt._energize(channel, max_voltage, i0):
                        break
                    i_prev = last_command = i0
            except Exception as e:  # noqa: BLE001
                if observer:
                    raise
                print(f"[Spec] initial command failed: {e}")

            until = step.get("until") or {}
            while not rt._stop_event.is_set():
                now = rt.time.time()
                elapsed = now - start
                step_elapsed = now - step_start
                if now > deadline:
                    stop_reason = "timeout"
                    break
                # Check the step end BEFORE spending ~2 s on a read.
                end_at = step.get("end_at_sec")
                if end_at is not None and (
                        elapsed > float(end_at) if step.get("end_inclusive")
                        else elapsed >= float(end_at)):
                    break
                if until.get("max_sec") is not None and step_elapsed >= float(until["max_sec"]):
                    break

                temp, temp_raw, temp_control, valid = reader.read(elapsed)
                rp._show_temperature(temp_raw if valid else None, interval)
                v_meas, i_meas, on = rt._read_power(channel)
                power_w = v_meas * i_meas
                if observer and not all(math.isfinite(v) for v in (v_meas, i_meas, power_w)):
                    stop_reason = "Invalid electrical readback"
                    break
                if v_meas > 1.0:
                    v_last = v_meas

                temp_set, ramp = setpoint(step, step_elapsed, temp_control)
                error = (temp_set - temp_control) if temp_set is not None else None
                step_target = float(step["target_c"]) if step_type in TEMPERATURE_STEPS else None

                # ---- safety: raw readings and supply readback, every step ----
                reason = safety.check_supply(
                    i_prev=i_prev if i_prev is not None else last_command,
                    v_meas=v_meas, i_meas=i_meas,
                )
                if not reason:
                    # The advisory shadow sees every tick that reached the readings.
                    shadow.update(model, elapsed, power_w, temp_control)
                    reason = safety.check_readings(
                        temp_raw=temp_raw, failed_reads=reader.failed_reads,
                        power_w=power_w, error=error, target=step_target,
                    )
                if reason:
                    stop_reason = reason
                    if reason != "temperature sensor lost":
                        stop_temp_raw = float(temp_raw)
                        stop_elapsed_sec = float(elapsed)
                        # Supply and frozen-reading stops cut the command first.
                        i_note = (0.0 if reason.startswith(("DC supply", "temperature reading frozen"))
                                  else last_command)
                        stop_sample = make_row(
                            elapsed, idx, step, label, temp_set if temp_set is not None else temp_raw,
                            temp, temp_raw, temp_control, i_note,
                            rt._infer_mode(max_voltage, i_note, v_meas, i_meas), True,
                        )
                        stop_sample["note"] = f"safety stop: {reason}"
                    break

                live = core.live_model(samples, ambient, feedforward_reference)
                if live:
                    model = live
                    if not live_logged:
                        live_logged = True
                        print(f"[Temperature control] learned the specimen live: "
                              f"C={live['c_thermal_j_per_k']:.1f} J/K, "
                              f"k={live['k_loss_w_per_k']:.3f} W/K (R2={live['r2']:.2f})")

                # ---- command ----
                cycle_dt = max(0.1, (elapsed - last_control_elapsed)
                               if last_control_elapsed is not None else interval)
                if step_type == "hold_power":
                    p_target = float(step["power_w"])
                    r_est = (v_meas / i_meas) if i_meas > 0.05 else probe_r
                    i_cmd = math.sqrt(p_target / r_est) if r_est else p_target / 10.0
                elif step_type in TEMPERATURE_STEPS:
                    guard = (step_target + float(step["guard_margin_c"])
                             if step.get("guard_margin_c") is not None else temp_set + 2.0)
                    i_cmd, i_trim = core.temperature_command(
                        model=model, tuning=tuning, phase=ramp["phase"], temp_set=temp_set,
                        temp_control=temp_control, temp_raw=temp_raw,
                        ramp_start_c=ramp["start"], ramp_target_c=step_target,
                        ramp_sec=ramp["sec"], ramp_elapsed=step_elapsed,
                        catchup=bool(step.get("catchup")), loss_ambient=loss_ambient,
                        probe_r=probe_r, v_last=v_last, max_current=max_current,
                        i_trim=i_trim, i_base=i_prev if i_prev is not None else last_command,
                        cycle_dt=cycle_dt, guard_threshold=guard,
                        trend=rt._recent_trend(samples),
                    )
                    if temp_raw > step_target + core.OVERSHOOT_STOP_C or temp_raw > max_temp - 2.0:
                        i_cmd = 0.0
                else:  # cool / wait
                    i_cmd = 0.0
                # Never keep heating on a failed read; a protocol run also
                # refuses any invalid reading.
                if reader.failed_reads >= 1 or (observer and not valid):
                    i_cmd = 0.0
                i_cmd = core.bound_command(
                    i_cmd, i_prev, max_current=max_current, max_power=max_power,
                    v_meas=v_meas, i_meas=i_meas, power_w=power_w, probe_r=probe_r,
                    tuning=tuning, cycle_dt=cycle_dt,
                )
                i_prev = last_command = i_cmd
                last_control_elapsed = elapsed

                if i_cmd > 0.02:
                    if not rt._energize(channel, max_voltage, i_cmd):
                        break
                else:
                    rt.power_ctrl.write_channel_params(channel, max_voltage, 0.0, False)

                v_meas, i_meas, on = rt._read_power(channel)
                power_w = v_meas * i_meas
                if observer and not all(math.isfinite(v) for v in (v_meas, i_meas, power_w)):
                    stop_reason = "Invalid electrical readback"
                    break
                mode = rt._infer_mode(max_voltage, i_cmd, v_meas, i_meas)
                if v_meas > 1.0:
                    v_last = v_meas

                row = make_row(elapsed, idx, step, label, temp_set, temp, temp_raw,
                               temp_control, i_cmd, mode, valid)
                samples.append(row)
                rp._record_supervision(row, max_power, label)
                write_row(row)
                if observer:
                    observer.sample(row, on, valid)
                    if rt._power_over_limit(power_w, observer.max_power_w):
                        power_over_count += 1
                        if power_over_count >= rt.POWER_TRIP_CONSECUTIVE:
                            stop_reason = f"power limit exceeded: {power_w:.3f} W"
                            break
                    else:
                        power_over_count = 0

                status_error = round(error, 2) if error is not None else None
                if target_report:
                    message = f"{label} {temp:.1f}/{temp_set:.1f} °C, {power_w:.1f} W"
                    print(f"[TempControl] {label} elapsed={elapsed:.1f}s T={temp:.2f} T*={temp_set:.2f} "
                          f"V={v_meas:.2f} I={i_meas:.3f} P={power_w:.1f} mode={mode} i_cmd={i_cmd:.3f}")
                else:
                    message = f"step {idx + 1}/{len(steps)} {step_type}: {temp:.1f} °C, {power_w:.1f} W"
                    print(f"[Spec] step {idx + 1} {step_type} elapsed={step_elapsed:.1f}s "
                          f"T={temp:.2f} P={power_w:.1f} i_cmd={i_cmd:.3f} mode={mode}")
                update(phase=label, elapsed=round(elapsed, 1),
                       temp_set=round(temp_set, 2) if temp_set is not None else None,
                       temp=round(temp, 2), temp_raw=round(temp_raw, 2),
                       temp_control=round(temp_control, 2), error=status_error,
                       voltage=round(v_meas, 3), current=round(i_meas, 3),
                       power=round(power_w, 2), i_cmd=round(i_cmd, 3), mode=mode,
                       strategy=strategy, message=message)
                rt.broadcast_event("state_changed", {"domain": "temp_control"})

                # ---- step termination ----
                if until.get("temp_below") is not None and valid and temp <= float(until["temp_below"]):
                    end_condition = "temp_below"
                    break
                if until.get("temp_at_least") is not None and valid and temp >= float(until["temp_at_least"]):
                    end_condition = "temp_at_least"
                    break
                if until.get("temp_stable"):
                    window.append((now, temp))
                    window = [(t, v) for (t, v) in window if now - t <= 20.0]
                    if len(window) >= 3:
                        span = window[-1][0] - window[0][0]
                        if span >= 15.0 and power_w > 0.5:
                            slope = (window[-1][1] - window[0][1]) / span
                            if valid and abs(slope) < 0.05:
                                end_condition = "temp_stable"
                                break
                if until.get("max_sec") is not None and step_elapsed >= float(until["max_sec"]):
                    if any(until.get(k) is not None and until[k] is not False
                           for k in ("temp_below", "temp_at_least", "temp_stable")):
                        end_condition = "time_limit"
                    break

                if target_report:
                    # Target runs keep one fixed tick grid across ramp and hold.
                    next_tick += interval
                    wait = next_tick - rt.time.time()
                    if wait <= 0:
                        next_tick = rt.time.time()
                        wait = 0.0
                else:
                    wait = interval - ((rt.time.time() - now) % interval)
                    # A time-limited step does not sleep past its end.
                    if until.get("max_sec") is not None:
                        remaining = float(until["max_sec"]) - (rt.time.time() - step_start)
                        if remaining < wait:
                            wait = max(0.2, remaining)
                rt._stop_event.wait(timeout=max(0.0, wait))

            # A time-based step checks its end before the next read, so take
            # one boundary sample at the requested end (a 30 s step must not
            # stop at 28 s on the chart).
            boundary_elapsed = rt.time.time() - start
            if (cfg.get("boundary_samples", True)
                    and not rt._stop_event.is_set()
                    and stop_reason == "completed"
                    and end_condition in ("duration", "time_limit")
                    and (not samples or samples[-1]["elapsed"] < boundary_elapsed - 0.25)):
                try:
                    temp, temp_raw, temp_control, valid = reader.read(boundary_elapsed)
                    rp._show_temperature(temp_raw if valid else None, interval)
                    v_meas, i_meas, on = rt._read_power(channel)
                    power_w = v_meas * i_meas
                    if v_meas > 1.0:
                        v_last = v_meas
                    temp_set, _ramp = setpoint(step, rt.time.time() - step_start, temp_control)
                    i_cmd = i_prev or 0.0
                    mode = rt._infer_mode(max_voltage, i_cmd, v_meas, i_meas)
                    row = make_row(boundary_elapsed, idx, step, label, temp_set, temp, temp_raw,
                                   temp_control, i_cmd, mode, valid)
                    samples.append(row)
                    rp._record_supervision(row, max_power, label)
                    write_row(row)
                    if observer:
                        observer.sample(row, on, valid)
                    update(phase=label, elapsed=round(boundary_elapsed, 1),
                           temp_set=round(temp_set, 2) if temp_set is not None else None,
                           temp=round(temp, 2), temp_raw=round(temp_raw, 2),
                           temp_control=round(temp_control, 2),
                           error=row["error"], voltage=round(v_meas, 3),
                           current=round(i_meas, 3), power=round(power_w, 2),
                           i_cmd=round(i_cmd, 3), mode=mode, strategy=strategy,
                           message=f"step {idx + 1}/{len(steps)} {step_type}: boundary {temp:.1f} °C")
                except Exception as boundary_error:  # noqa: BLE001
                    print(f"[Spec] boundary sample failed: {boundary_error}")

            step_rows = samples[step_sample_start:]
            # The first sample of a step is taken before its command reaches
            # the supply, so it still shows the previous step's power.
            power_rows = step_rows[1:] if len(step_rows) > 1 else step_rows
            step_raw_values = [
                float(s["temp_raw"]) for s in step_rows
                if s.get("valid", True) and s.get("temp_raw") is not None
            ]
            step_records.append({
                "index": idx + 1,
                "type": step_type,
                "end_condition": end_condition,
                "title": step.get("title") or step_type,
                "target_c": step.get("target_c"),
                "duration_sec": round(rt.time.time() - step_start, 1),
                "temp_start": round(step_temp_start, 2),
                "temp_end": round(reader.last_good, 2),
                "temp_end_raw": round(step_raw_values[-1], 3) if step_raw_values else None,
                "power_mean": round(
                    sum(s["power"] for s in power_rows) / max(1, len(power_rows)), 2
                ) if power_rows else 0.0,
            })

        if rt._stop_event.is_set():
            stop_reason = "stopped by user"
        if stop_sample is not None:
            samples.append(stop_sample)
            write_row(stop_sample, stop_sample["note"])
        control_loop_end = rt.time.time()
    except Exception as e:  # noqa: BLE001
        stop_reason = f"error: {e}"
        print(f"[TempControl] stopped: {e}")
        traceback.print_exc()
    finally:
        try:
            rt.power_ctrl.write_channel_params(channel, 0, 0, False)
        except Exception:  # noqa: BLE001
            pass
        try:
            f.close()
        except Exception:  # noqa: BLE001
            pass

    # ---- passive cooling: the monitor records it; the controller waits ----
    cool_sec = float(cfg.get("passive_cool_sec") or 0.0)
    if cool_sec > 0 and not rt._stop_event.is_set() and not stop_reason.startswith("error"):
        control_end_elapsed = float(samples[-1].get("elapsed") or 0.0) if samples else 0.0
        cool_start = rt.time.time()
        update(phase="cooling", elapsed_sec=round(control_end_elapsed, 2),
               message=f"cooling for {cool_sec:.0f}s (monitor recording)")
        while not rt._stop_event.is_set():
            cooled = rt.time.time() - cool_start
            if cooled >= cool_sec:
                break
            update(elapsed_sec=round(control_end_elapsed + cooled, 2),
                   cooling_remaining_sec=round(cool_sec - cooled, 1))
            rt._stop_event.wait(timeout=min(2.0, cool_sec - cooled))
        cooling_actual_sec = min(cool_sec, rt.time.time() - cool_start)

    # ---- stop the Lab OS monitor (it never touches the PSU) ----
    if monitor_started:
        try:
            rt.lab_os_client.stop_monitor()
            print(f"[TempControl] Lab OS monitor stopped: plan='{monitor_plan}' "
                  f"({monitor_plan_id}), batch={monitor_batch}")
        except Exception as exc:  # noqa: BLE001
            monitor_error = str(exc)
            print(f"[TempControl] failed to stop the Lab OS monitor: {exc}")
    update(recording=False)

    result = {
        "cfg": cfg,
        "run_id": run_id,
        "run_dir": run_dir,
        "csv_path": csv_path,
        "samples": samples,
        "step_records": step_records,
        "stop_reason": stop_reason,
        "stop_temp_raw": stop_temp_raw,
        "stop_elapsed_sec": stop_elapsed_sec,
        "ambient": ambient,
        "probe_r": probe_r,
        "tuning": tuning,
        "strategy": strategy,
        "model": model,
        "feedforward_initial_profile": feedforward_initial_profile,
        "shadow": shadow.summary(),
        "monitor": {
            "monitor_plan": monitor_plan,
            "monitor_plan_id": monitor_plan_id,
            "monitor_batch": monitor_batch,
            "monitor_sample_sec": cfg.get("sample_sec"),
            "monitor_error": monitor_error,
        },
        "run_started_at": run_started_at,
        "start": start,
        "control_loop_end": control_loop_end,
        "cooling_actual_sec": cooling_actual_sec,
        "finished_at": datetime.datetime.now(),
    }
    build_summary, record_history = report or (_spec_summary, None)
    summary = build_summary(result)
    with open(os.path.join(run_dir, "summary.json"), "w", encoding="utf-8") as sf:
        json.dump(summary, sf, ensure_ascii=False, indent=2)
    if record_history:
        record_history(result, summary)
    with rt._lock:
        rt._last_result = summary
        rt._state.update({
            "running": False,
            "phase": "done" if stop_reason == "completed" else "stopped",
            "finished_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "message": stop_reason,
        })
    rt.broadcast_event("state_changed", {"domain": "temp_control"})
    print(f"[TempControl] finished: {stop_reason}")
    return summary


def _spec_summary(result):
    cfg = result["cfg"]
    samples = result["samples"]
    model = result["model"]
    step_records = result["step_records"]
    target_steps = [
        r for r in step_records
        if r.get("target_c") is not None and r.get("temp_end_raw") is not None
    ]
    hold_steps = [r for r in target_steps if r.get("type") == "hold_temp"]
    return {
        "run_id": result["run_id"],
        "mode": "spec",
        "name": cfg.get("name"),
        "stop_reason": result["stop_reason"],
        "stop_temp_c": round(result["stop_temp_raw"], 3) if result["stop_temp_raw"] is not None else None,
        "stop_elapsed_sec": (
            round(result["stop_elapsed_sec"], 3) if result["stop_elapsed_sec"] is not None else None
        ),
        "ambient_c": result["ambient"],
        "environment_note": cfg.get("environment_note"),
        "probe_r": round(result["probe_r"], 3) if result["probe_r"] else None,
        "known_profile": cfg.get("known_profile"),
        "profile_selection_source": cfg.get("profile_selection_source"),
        "plan_estimate": cfg.get("plan_estimate"),
        "feedforward_initial_profile": result["feedforward_initial_profile"],
        "feedforward_profile": model["name"] if model else None,
        "feedforward_final_profile": model["name"] if model else None,
        "feedforward_model": model,
        "strategy": result["strategy"],
        "control_tuning": result["tuning"],
        "steps": step_records,
        "target_reached_any": any(
            float(r["temp_end_raw"]) >= float(r["target_c"]) for r in target_steps
        ),
        "target_reached_final": bool(
            target_steps
            and float(target_steps[-1]["temp_end_raw"]) >= float(target_steps[-1]["target_c"])
        ),
        "target_held": (
            all(float(r["temp_end_raw"]) >= float(r["target_c"]) for r in hold_steps)
            if hold_steps else None
        ),
        "final_temp": samples[-1]["temp"] if samples else None,
        "final_temp_raw": samples[-1].get("temp_raw") if samples else None,
        "final_temp_control": samples[-1].get("temp_control") if samples else None,
        "max_temp": max((s["temp"] for s in samples), default=None),
        "max_temp_raw": max((s.get("temp_raw", s["temp"]) for s in samples), default=None),
        "max_temp_control": max((s.get("temp_control", s["temp"]) for s in samples), default=None),
        **result["shadow"],
        "samples": len(samples),
        "csv": result["csv_path"],
        **result["monitor"],
        "agent_decisions": list(rt._agent_decisions),
        "agent_phase": rt._agent_decisions[-1]["decision"] if rt._agent_decisions else None,
    }
