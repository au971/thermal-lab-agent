"""Experiment monitoring loop: schedule samples, read power telemetry, start/stop threads."""

import csv
import datetime
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from core.power_supply import read_voltage_current
from services.monitor_readings import MonitorReadings
from utils.time_utils import format_elapsed_str

DATA_DIR = os.path.abspath("collected_data")

@dataclass
class ExperimentRunState:

    is_running: bool = False
    runner: str = "manual"
    channel: Optional[str] = None
    thread: Optional[threading.Thread] = None
    batch_id: Optional[str] = None
    plan_id: Optional[str] = None
    cam_id: Optional[str] = None
    last_sample_elapsed: Optional[float] = None
    monitor_readings: Optional[MonitorReadings] = None
    stop_event: threading.Event = field(default_factory=threading.Event)

    vlm_node_config: dict = field(default_factory=dict)

    autonomous_state: dict = field(default_factory=lambda: {
        "running": False,
        "plan_id": None,
        "plan_name": None,
        "current_round": 0,
        "total_rounds": 0,
        "phase": "idle",
        "current_temp": None,
        "rounds_done": 0,
        "anomaly_message": None,
    })
    autonomous_thread: Optional[threading.Thread] = None
    autonomous_stop_event: threading.Event = field(default_factory=threading.Event)
    autonomous_pause_event: threading.Event = field(default_factory=threading.Event)
    resume_action: str = "continue"

_run_state = ExperimentRunState()

def get_run_state() -> ExperimentRunState:

    return _run_state

def get_live_temperatures():
    st = get_run_state()
    readouts = st.monitor_readings
    auto = st.autonomous_state
    if not st.is_running or readouts is None:
        return {}
    if auto["running"] and auto["phase"] in ("idle", "anomaly", "done"):
        return {}
    if st.autonomous_thread and st.autonomous_thread.is_alive() and st.autonomous_stop_event.is_set():
        return {}
    return readouts.snapshot()

def vlm_monitoring_loop(video_manager, plan_id: str, cam_id: str, run_timestamp: str):

    from services.vlm_service import analyze_current_frame_temperature

    print(f"[VLM Monitor] Monitoring main loop started, current run batch timestamp: {run_timestamp}")

    step_count = 0
    loop_start_time = time.time()

    while not get_run_state().stop_event.is_set():
        sample_interval_sec = get_run_state().vlm_node_config.get("sample_interval", 60.0)

        elapsed_sec = step_count * sample_interval_sec

        if get_run_state().stop_event.is_set():
            break

        sample_time = datetime.datetime.now()

        current_volt, current_curr = read_voltage_current(getattr(get_run_state(), "channel", None) or "CH1")

        analyze_current_frame_temperature(
            video_manager, plan_id, cam_id, run_timestamp, elapsed_sec,
            current_volt=current_volt, current_curr=current_curr,
            sample_time=sample_time,
        )
        get_run_state().last_sample_elapsed = float(elapsed_sec)

        step_count += 1

        # Do not keep sampling past the requested heat+cool window while the
        # controller is still finalizing (a slow final OCR can otherwise add a
        # phantom 70 s point to a 60 s run). The stop path still records one
        # boundary sample if the grid did not land exactly on the end.
        planned_end = (
            float(get_run_state().vlm_node_config.get("heat_duration") or 0.0)
            + float(get_run_state().vlm_node_config.get("cool_duration") or 0.0)
        )
        if planned_end > 0 and step_count * sample_interval_sec > planned_end:
            print(f"[VLM Monitor] reached planned end {planned_end:.1f}s; stopping grid")
            break

        target_next_time = loop_start_time + (step_count * sample_interval_sec)

        real_wait_sec = target_next_time - time.time()

        if real_wait_sec > 0:
            print(f"[VLM Monitor] Entering deadlock-free wait, dynamically compensated interval: {real_wait_sec:.2f}s (target interval: {sample_interval_sec}s)...")
            stopped = get_run_state().stop_event.wait(timeout=real_wait_sec)
            if stopped:
                break
        else:
            print(f"[VLM Monitor] Warning: Loop execution lag detected ({abs(real_wait_sec):.2f}s)! Skipping sleep to stay aligned with wall clock.")

def start_vlm_monitor(video_manager, plan_id, cam_id: str):

    st = get_run_state()

    st.stop_event.set()
    st.is_running = False
    time.sleep(0.1)

    st.stop_event.clear()
    st.batch_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    st.monitor_readings = MonitorReadings(st.batch_id)
    st.is_running = True
    st.plan_id = plan_id
    st.cam_id = cam_id
    st.last_sample_elapsed = None

    st.thread = threading.Thread(target=vlm_monitoring_loop, args=(video_manager, plan_id, cam_id, st.batch_id), daemon=True)
    st.thread.start()
    return True

def stop_vlm_monitor():

    from services.vlm_service import wait_for_pending_workers

    st = get_run_state()

    st.is_running = False
    st.stop_event.set()

    if st.thread is not None and st.thread is not threading.current_thread():
        st.thread.join()

    wait_for_pending_workers()

    print(f"[VLM Monitor] Experiment stopped. Current active plan ID remains: {st.plan_id}")
    return True

def capture_monitor_final_sample():
    """Record one boundary sample after the fixed-grid loop stops.

    The monitor loop checks its stop event between grid points, so stopping it
    at the end of a 30 s run could leave the chart at 28 s. This captures the
    final observed state before the monitor is considered closed.
    """
    st = get_run_state()
    if (not getattr(st, "thread", None) or not st.plan_id
            or not st.cam_id or not st.batch_id):
        return False
    from core.video import get_video_manager
    from services.vlm_service import analyze_current_frame_temperature, wait_for_pending_workers

    start_time = st.vlm_node_config.get("start_time")
    actual_elapsed = max(0.0, time.time() - float(start_time)) if start_time else 0.0
    planned_end = (
        float(st.vlm_node_config.get("heat_duration") or 0.0)
        + float(st.vlm_node_config.get("cool_duration") or 0.0)
    )
    # Normal completion gets the planned end time; an early safety/manual stop
    # keeps its actual elapsed time.
    elapsed = min(actual_elapsed, planned_end) if planned_end > 0 else actual_elapsed
    # The fixed grid may already contain the boundary sample. Do not append a
    # second row at the same elapsed time (the chart would show two 100 s points).
    last_sample = getattr(st, "last_sample_elapsed", None)
    if last_sample is not None and elapsed - float(last_sample) < 0.5:
        print(f"[VLM Monitor] final sample skipped; grid already at {float(last_sample):.1f}s")
        return False
    # A normal completed run whose remaining tail is shorter than one sample
    # interval stays on the fixed grid. Example: a 45+60+30=135 s run samples
    # 0,10,...,130; the trailing 5 s cooling tail is not plotted, so the chart
    # keeps uniform 10 s spacing. An early/safety stop still records its actual
    # end point because that point is the stop event, not a cooling tail.
    sample_sec = float(st.vlm_node_config.get("sample_interval") or 0.0)
    normal_completion = planned_end > 0 and actual_elapsed >= planned_end - 0.5
    if (normal_completion and sample_sec > 0 and last_sample is not None
            and 0.0 < elapsed - float(last_sample) < sample_sec):
        print(
            f"[VLM Monitor] final tail skipped; normal completion at {elapsed:.1f}s "
            f"is off-grid after {float(last_sample):.1f}s (sample {sample_sec:.1f}s)"
        )
        return False
    sample_time = datetime.datetime.now()
    try:
        voltage, current = read_voltage_current(getattr(get_run_state(), "channel", None) or "CH1")
    except Exception:
        voltage, current = 0.0, 0.0
    try:
        analyze_current_frame_temperature(
            get_video_manager(), st.plan_id, st.cam_id, st.batch_id, elapsed,
            current_volt=voltage, current_curr=current, sample_time=sample_time,
        )
        st.last_sample_elapsed = float(elapsed)
        wait_for_pending_workers(timeout=10)
        print(f"[VLM Monitor] final sample recorded at {elapsed:.1f}s")
    except Exception as exc:
        print(f"[VLM Monitor] final sample failed: {exc}")
        return False
    return True


def get_latest_batch_csv(plan_id: str) -> Optional[str]:

    plan_dir = os.path.join(DATA_DIR, plan_id)
    if not os.path.exists(plan_dir):
        return None

    csv_files = []
    for root, _, files in os.walk(plan_dir):
        for file in files:
            if file.endswith('.csv'):
                full_path = os.path.join(root, file)
                csv_files.append((full_path, os.path.getmtime(full_path)))

    if csv_files:
        csv_files.sort(key=lambda x: x[1], reverse=True)
        return csv_files[0][0]
    return None

def update_csv_durations(csv_path: str, actual_heat_str: str, actual_cool_str: str):

    if not csv_path or not os.path.exists(csv_path):
        return
    try:
        lines = []
        with open(csv_path, 'r', encoding='utf-8-sig') as f:
            reader = csv.reader(f)
            rows = list(reader)

        if not rows:
            return

        header = rows[0]
        heat_idx, cool_idx = -1, -1

        for idx, col in enumerate(header):
            col_clean = col.strip()
            if col_clean == 'Heat':
                heat_idx = idx
            elif col_clean == 'Cool':
                cool_idx = idx

        if heat_idx != -1 or cool_idx != -1:
            for row in rows[1:]:
                if heat_idx != -1 and heat_idx < len(row):
                    row[heat_idx] = actual_heat_str
                if cool_idx != -1 and cool_idx < len(row):
                    row[cool_idx] = actual_cool_str

            with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f:
                writer = csv.writer(f)
                writer.writerows(rows)
    except Exception as e:
        print(f"[CSV Update Error] Failed to write actual Heat/Cool duration: {e}")

def start_experiment(video_manager, plan_id: str, cam_id: str, settings, *, runner="manual", channel="CH1") -> dict:

    st = get_run_state()

    if settings and settings.sample_interval_sec > 0:
        st.vlm_node_config["sample_interval"] = settings.sample_interval_sec
        st.vlm_node_config["heat_duration"] = settings.heat_duration_sec
        st.vlm_node_config["cool_duration"] = settings.cool_duration_sec
        st.vlm_node_config["start_mode"] = settings.start_mode
        st.vlm_node_config["data_labels"] = settings.data_labels
        st.vlm_node_config["start_time"] = time.time()

    st.runner = runner
    st.channel = channel
    started = start_vlm_monitor(video_manager, plan_id=plan_id, cam_id=cam_id)
    mode_text = settings.start_mode if settings else "Start with Both"
    return {
        "status": "started" if started else "already_running",
        "message": f"Experiment monitoring activated ({mode_text}, view: {cam_id})"
    }

def stop_experiment(plan_id: str, channel: str) -> dict:

    st = get_run_state()
    cfg = st.vlm_node_config

    start_time = cfg.get("start_time")
    planned_heat = cfg.get("heat_duration", 0)
    planned_cool = cfg.get("cool_duration", 0)

    actual_heat_str = format_elapsed_str(planned_heat)
    actual_cool_str = format_elapsed_str(planned_cool)

    if start_time:
        actual_total_sec = int(time.time() - start_time)

        actual_heat_sec = min(actual_total_sec, planned_heat)

        remaining_sec = max(0, actual_total_sec - planned_heat)
        actual_cool_sec = min(remaining_sec, planned_cool)

        actual_heat_str = format_elapsed_str(actual_heat_sec)
        actual_cool_str = format_elapsed_str(actual_cool_sec)

        cfg["actual_heat_str"] = actual_heat_str
        cfg["actual_cool_str"] = actual_cool_str

    start_mode = cfg.get("start_mode", "")
    if start_mode in ("Start with DC", "Start with Both"):
        try:
            from core.power_supply import power_ctrl
            power_ctrl.cut_output(channel)
        except Exception as e:
            print(f"[Hardware Error] Fallback power supply output shutdown failed: {e}")

    try:
        from core.laser_controller import laser_ctrl
        laser_ctrl.turn_off()
    except:
        pass

    stop_res = stop_vlm_monitor()
    st = get_run_state()
    st.autonomous_stop_event.set()
    st.autonomous_pause_event.set()
    st.autonomous_state["running"] = False

    csv_path = None
    if isinstance(stop_res, dict) and "csv_path" in stop_res:
        csv_path = stop_res["csv_path"]
    else:

        plan_name = plan_id
        try:
            from database import SessionLocal
            from services.plan_service import find_best_matching_plan
            db = SessionLocal()
            try:
                plan = find_best_matching_plan(db, plan_id)
                if plan:
                    plan_name = plan.name
            finally:
                db.close()
        except Exception:
            pass
        csv_path = get_latest_batch_csv(plan_name)

    if csv_path:
        update_csv_durations(csv_path, actual_heat_str, actual_cool_str)

    return {"status": "stopped", "message": "Experiment monitoring stopped, actual duration persisted to disk, hardware output disconnected"}
