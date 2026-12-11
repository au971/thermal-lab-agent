"""Fixed-power calibration run (C/k identification)."""

import csv
import datetime
import json
import math
import os
import time
import traceback

import numpy as np

from core.events import broadcast_event
from automation.control_law import _clamp
from core.power_supply import power_ctrl
from core.video import get_video_manager
from automation.control import lifecycle as lc
from automation.control import preflight as pf
from automation.control import reporting as rp
from automation.control import runtime as rt



def _run_calibration(cfg):
    """Apply a fixed low power and record T(t) to identify C and k.

    The agent does not know the specimen it is heating, so the first run is an
    open-loop step at low power instead of a closed loop. The data is fitted
    to dT/dt = (P - k*(T-Tamb)) / C and stored as a thermal profile.
    """

    channel = cfg["channel"]
    cam_id = cfg["cam_id"]
    power_target = cfg["calib_power_w"]
    duration = cfg["calib_duration_sec"]
    max_temp = cfg["calib_max_temp_c"]
    max_current = cfg["max_current_a"]
    max_voltage = cfg["max_voltage_v"]
    max_power = cfg["max_power_w"]
    interval = cfg["sample_interval_sec"]
    profile_name = cfg["profile_name"]

    video_manager = get_video_manager()
    run_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    with rt._lock:
        rt._state["run_id"] = run_id
    run_dir = os.path.join(rt.DATA_DIR, run_id)
    os.makedirs(run_dir, exist_ok=True)
    csv_path = os.path.join(run_dir, "samples.csv")
    samples = []
    last_temp = None
    last_good_temp = None
    failed_reads = 0
    i_cmd = 0.0
    probe_r = None
    stop_reason = "completed"

    def update(**kw):
        with rt._lock:
            rt._state.update(kw)
            rt._state["last_update"] = datetime.datetime.now().isoformat(timespec="seconds")

    ambient = float(cfg["ambient"])
    last_temp = last_good_temp = ambient

    try:
        update(phase="probing", temp=ambient, message=f"Calibration: initial {ambient:.1f} °C")

        # ---- short resistance probe (2 s at low power) ----
        try:
            v_probe = min(5.0, max_voltage)
            i_probe = min(0.5, max_current)
            if rt._energize(channel, v_probe, i_probe) and not rt._stop_event.wait(2.0):
                pv, pi, _ = rt._read_power(channel)
                if pi > 0.02:
                    probe_r = pv / pi
        except Exception as e:
            print(f"[TempControl] resistance probe failed: {e}")
        finally:
            power_ctrl.write_channel_params(channel, 0, 0, False)
        update(message=f"Load resistance ~ {probe_r:.2f} ohm" if probe_r else "Load resistance unknown")

        # ---- fixed initial current for the requested power ----
        if probe_r and probe_r > 0.05:
            i_cmd = math.sqrt(power_target / probe_r)
        else:
            i_cmd = power_target / 10.0
        i_cmd = _clamp(i_cmd, 0.05, min(2.0, max_current))
        update(phase="calib", i_cmd=round(i_cmd, 3))

        f = open(csv_path, "w", newline="", encoding="utf-8")
        writer = csv.writer(f)
        writer.writerow([
            "timestamp", "elapsed_s", "phase", "temp_set_c", "temp_c", "error_c",
            "v_set", "i_set", "v_meas", "i_meas", "power_w", "mode", "note",
        ])

        start = time.time()
        next_tick = start

        while not rt._stop_event.is_set():
            elapsed = time.time() - start
            if elapsed > duration + 30.0:
                stop_reason = "timeout"
                break
            if elapsed >= duration:
                stop_reason = "completed"
                break

            temp = rt._read_temp(video_manager, cam_id, samples=1)
            valid = temp is not None
            if temp is None:
                failed_reads += 1
                print(f"[TempControl] calibration temp read failed ({failed_reads}/2)")
                temp = last_good_temp
            else:
                failed_reads = 0
                if last_temp is not None and abs(temp - last_temp) > 5.0:
                    temp = last_good_temp
                    valid = False
                else:
                    last_good_temp = temp
            last_temp = temp
            rp._show_temperature(temp if valid else None, interval)

            v_meas, i_meas, on = rt._read_power(channel)
            power_w = v_meas * i_meas

            if temp is not None and temp >= 129.0:
                stop_reason = f"sensor saturated at {temp:.1f} °C (>=129 °C)"
                break
            if temp is not None and temp >= max_temp:
                stop_reason = f"calibration guard: {temp:.1f} °C >= {max_temp:.0f} °C"
                break
            if failed_reads >= 2:
                stop_reason = "temperature sensor lost"
                break

            # The specimen is unknown: hold the requested power, not the current.
            # R rises with temperature, so trim the setpoint when measured
            # power drifts away from the target.
            if failed_reads >= 1:
                i_cmd = 0.0
            elif on and v_meas > 0.5:
                if power_w > power_target * 1.25:
                    i_cmd *= 0.90
                elif power_w < power_target * 0.75:
                    i_cmd *= 1.05
            i_cmd = _clamp(i_cmd, 0.0, min(2.0, max_current))
            if v_meas > 0.5:
                i_cmd = min(i_cmd, max_power / v_meas)

            on_cmd = i_cmd > 0.02
            if on_cmd:
                if not rt._energize(channel, max_voltage, i_cmd):
                    break
            else:
                power_ctrl.write_channel_params(channel, max_voltage, 0.0, False)

            v_meas, i_meas, on = rt._read_power(channel)
            power_w = v_meas * i_meas
            mode = rt._infer_mode(max_voltage, i_cmd, v_meas, i_meas)

            row = {
                "elapsed": round(elapsed, 2),
                "phase": "calib",
                "temp_set": None,
                "temp": round(temp, 3) if temp is not None else None,
                "error": None,
                "v_set": max_voltage,
                "i_set": round(i_cmd, 3),
                "v_meas": round(v_meas, 3),
                "i_meas": round(i_meas, 3),
                "power": round(power_w, 3),
                "mode": mode,
            }
            samples.append(row)
            writer.writerow([
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                row["elapsed"], row["phase"], "", row["temp"] or "",
                "", row["v_set"], row["i_set"], row["v_meas"],
                row["i_meas"], row["power"], row["mode"], "",
            ])
            f.flush()

            update(
                phase="calib", elapsed=round(elapsed, 1), temp_set=None,
                temp=round(temp, 2) if temp is not None else None, error=None,
                voltage=round(v_meas, 3), current=round(i_meas, 3),
                power=round(power_w, 2), i_cmd=round(i_cmd, 3), mode=mode,
                message=f"calibrating {power_w:.1f}/{power_target:.1f} W, {temp:.1f} °C",
            )
            broadcast_event("state_changed", {"domain": "temp_control"})
            print(f"[TempControl] calib elapsed={elapsed:.1f}s T={temp} "
                  f"V={v_meas:.2f} I={i_meas:.3f} P={power_w:.1f} mode={mode} i_cmd={i_cmd:.3f}")

            next_tick += interval
            wait = next_tick - time.time()
            if wait > 0:
                rt._stop_event.wait(timeout=wait)
            else:
                next_tick = time.time()

        if rt._stop_event.is_set():
            stop_reason = "stopped by user"
        f.close()

    except Exception as e:
        stop_reason = f"error: {e}"
        print(f"[TempControl] calibration stopped: {e}")
        traceback.print_exc()
    finally:
        try:
            power_ctrl.write_channel_params(channel, 0, 0, False)
        except Exception:
            pass
        try:
            if 'f' in locals() and not f.closed:
                f.close()
        except Exception:
            pass

    powered = [s for s in samples if (s.get("power") or 0.0) > 0.5]
    power_mean = float(np.mean([s["power"] for s in powered])) if powered else 0.0
    temp_start = samples[0]["temp"] if samples else ambient
    temp_end = samples[-1]["temp"] if samples else None
    rise = (temp_end - temp_start) if (temp_end is not None and temp_start is not None) else 0.0

    c_thermal, k_loss, r2 = rt._fit_thermal_model(samples, ambient)
    profile = {
        "name": profile_name or f"specimen_{run_id}",
        "mode": "calibration",
        "cam_id": cam_id,
        "ambient_c": ambient,
        "calib_power_w": power_target,
        "power_mean_w": round(power_mean, 3),
        "r_cold_ohm": round(probe_r, 3) if probe_r else None,
        "temp_start_c": temp_start,
        "temp_end_c": temp_end,
        "rise_c": round(rise, 2),
        "duration_sec": duration,
        "c_thermal_j_per_k": c_thermal,
        "k_loss_w_per_k": k_loss,
        "tau_sec": (c_thermal / k_loss) if (c_thermal and k_loss) else None,
        "fit_r2": r2,
        "samples": len(samples),
        "run_id": run_id,
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    profile["fit_valid"] = bool(
        stop_reason == "completed"
        and c_thermal and k_loss and r2 is not None and r2 >= 0.6
        and rise >= 2.0 and len(powered) >= 8
        and 1.0 <= c_thermal <= 1e7 and 1e-5 <= k_loss <= 100.0
    )
    profile["active"] = False
    profile["saved_by_agent"] = False
    if profile["fit_valid"]:
        profile["max_steady_c_at_power"] = ambient + power_mean / k_loss
        profile["power_for_50c_w"] = round(k_loss * max(1.0, 50.0 - ambient), 2)
        profile["power_for_85c_w"] = round(k_loss * max(1.0, 85.0 - ambient), 2)
        profile["note"] = "profile candidate; not active until the agent promotes it"
    else:
        profile["note"] = "low-confidence fit; not a profile candidate"

    summary = {
        "run_id": run_id,
        "mode": "calibration",
        "stop_reason": stop_reason,
        "power_target_w": power_target,
        "power_mean_w": round(power_mean, 3),
        "max_power_w": max_power,
        "ambient_c": ambient,
        "temp_start_c": temp_start,
        "temp_end_c": temp_end,
        "rise_c": round(rise, 2),
        "samples": len(samples),
        "profile_candidate": profile,
        "csv": csv_path,
    }
    with open(os.path.join(run_dir, "summary.json"), "w", encoding="utf-8") as sf:
        json.dump(summary, sf, ensure_ascii=False, indent=2)
    with rt._lock:
        rt._last_result = summary
        rt._state.update({
            "running": False,
            "phase": "done" if stop_reason == "completed" else "stopped",
            "finished_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "message": stop_reason,
        })
    broadcast_event("state_changed", {"domain": "temp_control"})
    print(f"[Temperature calibration] finished: {stop_reason}")


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------


def _start_calibration(cfg, cam_id, owner):
    """Normalize and launch a fixed-power calibration run."""
    limits = rt.device_safety_limits()
    power_w = _clamp(float(cfg.get("power_w") or 5.0), 0.5, 10.0)
    duration = _clamp(float(cfg.get("duration_sec") or 120.0), 30.0, rt.SAFETY["calibration_max_sec"])
    max_temp = _clamp(float(cfg.get("max_temp_c") or limits["max_temp_c"]), 0.0, limits["max_temp_c"])
    max_current = _clamp(float(cfg.get("max_current_a") or limits["max_current_a"]), 0.0, limits["max_current_a"])
    max_voltage = _clamp(float(cfg.get("max_voltage_v") or limits["max_voltage_v"]), 0.0, limits["max_voltage_v"])
    max_power = _clamp(float(cfg.get("max_power_w") or 6.0), 1.0, limits["max_power_w"])
    interval = _clamp(float(cfg.get("sample_interval_sec") or rt.SAFETY["sample_interval_sec"]), 2.0, 15.0)

    power_w = min(power_w, max_power)
    # Identification must stay well below the safety envelope; the guard also
    # ends the run if the unknown specimen heats faster than expected.
    calib_max_temp = min(max_temp, 65.0)

    norm = {
        "cam_id": cam_id,
        "channel": str(cfg.get("channel") or "CH1"),
        "target_c": calib_max_temp,
        "calib_power_w": power_w,
        "calib_duration_sec": duration,
        "calib_max_temp_c": calib_max_temp,
        "max_temp_c": max_temp,
        "max_current_a": max_current,
        "max_voltage_v": max_voltage,
        "max_power_w": max_power,
        "sample_interval_sec": interval,
        "profile_name": cfg.get("profile_name") or None,
    }

    ambient = pf._preflight(norm)
    norm["ambient"] = ambient

    with rt._lock:
        rt._state.update({
            "running": True,
            "phase": "starting",
            "cam_id": cam_id,
            "channel": norm["channel"],
            "target_c": None,
            "ramp_sec": None,
            "hold_sec": None,
            "elapsed": 0.0,
            "temp_set": None,
            "temp": round(ambient, 2),
            "error": None,
            "voltage": None,
            "current": None,
            "power": None,
            "i_cmd": None,
            "mode": None,
            "profile_name": norm["profile_name"],
            "message": f"calibration at {power_w:.1f} W from {ambient:.1f} °C",
            "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
        })
    print(f"[Temperature calibration] started: {cam_id}, {power_w:.1f} W for {duration:.0f}s")
    out = {k: v for k, v in norm.items() if k not in ("target_c", "max_temp_c")}
    lc._launch_owned_worker(_run_calibration, norm, owner)
    return {"status": "started", "mode": "calibration", **out}

