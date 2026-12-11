"""Lab OS-owned VLM monitor session.

This is the recording/observation owner: fixed Sample clock, all active camera
frames, snapshots, plan/chart, independent of the automation controller's ~2 s
temperature reads. The controller only starts/stops it for a recorded run; it
never consumes the monitor's temperature as a control input.
"""

import json
import time

from core.video import get_video_manager
from database import SessionLocal
from models import PlanDB
from services import experiment_service
from services.plan_service import PlanService, find_best_matching_plan

AGENT_CONTROL_PLAN = "Agent Control"
AGENT_CONTROL_MODE = "Agent Control"


def _resolve_plan(db, plan_id):
    if plan_id:
        plan = find_best_matching_plan(db, plan_id)
        if not plan:
            raise ValueError(f"No experiment plan with name or ID '{plan_id}' found")
        return plan
    plan = db.query(PlanDB).filter(PlanDB.name == AGENT_CONTROL_PLAN).first()
    if plan:
        return plan
    return PlanService.create_new_plan(
        db, name=AGENT_CONTROL_PLAN, created_by="Lab Agent", tags=["temperature"]
    )


def _save_plan_defaults(plan, sample_sec, heat_sec, cool_sec, start_mode):
    try:
        params = json.loads(plan.parameters) if plan.parameters else {}
        params["sample_interval_sec"] = sample_sec
        params["heat_duration_sec"] = heat_sec
        params["cool_duration_sec"] = cool_sec
        params.setdefault("manual_start_mode", params.get("start_mode", "Start VLM Only"))
        params["start_mode"] = start_mode
        plan.parameters = json.dumps(params)
    except Exception as exc:
        print(f"[VLM Monitor] failed to update plan defaults: {exc}")


def start_monitor(cam_id, plan_id=None, sample_sec=10.0, heat_sec=0.0,
                  cool_sec=0.0, start_mode=AGENT_CONTROL_MODE):
    """Start the fixed-step Lab OS monitor. It records plan/chart/snapshots."""
    if cam_id not in {f"cam{i}" for i in range(1, 7)}:
        raise ValueError("cam_id must be one of cam1..cam6")
    sample_sec = max(2, min(120, int(round(float(sample_sec or 10.0)))))
    heat_sec = max(0.0, float(heat_sec or 0.0))
    cool_sec = max(0.0, float(cool_sec or 0.0))

    st = experiment_service.get_run_state()
    if st.is_running:
        raise RuntimeError("A VLM monitor is already running; stop it before starting another one")

    db = SessionLocal()
    try:
        plan = _resolve_plan(db, plan_id)
        plan_id, plan_name = plan.plan_id, plan.name
        _save_plan_defaults(plan, sample_sec, heat_sec, cool_sec, start_mode)
        db.commit()
    finally:
        db.close()

    cfg = st.vlm_node_config
    cfg["sample_interval"] = sample_sec
    cfg["heat_duration"] = heat_sec
    cfg["cool_duration"] = cool_sec
    cfg["start_mode"] = start_mode or AGENT_CONTROL_MODE
    cfg["data_labels"] = None
    cfg["start_time"] = time.time()

    st.runner = "vlm-monitor"
    st.channel = None
    started = experiment_service.start_vlm_monitor(
        get_video_manager(), plan_id=plan_id, cam_id=cam_id
    )
    if not started:
        raise RuntimeError("The VLM monitor did not start")

    return {
        "status": "success",
        "monitor_id": st.batch_id,
        "batch_id": st.batch_id,
        "plan_id": plan_id,
        "plan_name": plan_name,
        "sample_sec": sample_sec,
        "heat_sec": heat_sec,
        "cool_sec": cool_sec,
        "start_mode": cfg["start_mode"],
        "cam_id": cam_id,
    }


def stop_monitor():
    st = experiment_service.get_run_state()
    was_running = bool(st.is_running)
    plan_id = st.plan_id
    batch_id = st.batch_id
    experiment_service.stop_vlm_monitor()
    if was_running:
        experiment_service.capture_monitor_final_sample()
    return {
        "status": "success",
        "was_running": was_running,
        "plan_id": plan_id,
        "batch_id": batch_id,
    }


def get_monitor_status():
    st = experiment_service.get_run_state()
    return {
        "status": "success",
        "running": bool(st.is_running),
        "plan_id": st.plan_id,
        "batch_id": st.batch_id,
        "sample_interval": st.vlm_node_config.get("sample_interval"),
        "start_mode": st.vlm_node_config.get("start_mode"),
    }
