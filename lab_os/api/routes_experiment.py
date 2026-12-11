"""Experiment control endpoints."""

import os
import io
import csv
import time
import json
import shutil
import zipfile
from io import BytesIO
from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from database import get_db
from utils.time_utils import format_elapsed_str, parse_elapsed_sec
import services.vlm_service as vlm_service
import services.experiment_service as experiment_service
from services.hardware_ownership import HardwareBusyError, hardware_change
from services import vlm_providers
from core.power_supply import power_ctrl
from core.video import get_video_manager
from schemas import VLMSettings, ExperimentSettings
from core.events import broadcast_event
from services.plan_service import find_best_matching_plan, filter_csv_columns

DATA_DIR = os.path.abspath("collected_data")
router = APIRouter(prefix="/api/experiment", tags=["Experiment Automation and Control Center"])

@router.get("/status", summary="Get the current experiment state and config")
def get_experiment_status():

    state = experiment_service.get_run_state()
    plan_id = state.plan_id
    plan_name = plan_id

    if plan_id:
        try:
            from database import SessionLocal
            from services.plan_service import find_best_matching_plan
            db = SessionLocal()
            try:
                plan = find_best_matching_plan(db, plan_id)
                if plan:
                    plan_id = plan.plan_id
                    plan_name = plan.name
            finally:
                db.close()
        except Exception:
            pass
    return {
        "batch_id": state.batch_id,
        "is_running": state.is_running,
        "runner": state.runner if state.is_running else None,
        "channel": state.channel if state.is_running else None,
        "plan_id": plan_id,
        "plan_name": plan_name,
        "config": {
            "heat_duration": vlm_service.vlm_node_config.get("heat_duration", 0),
            "cool_duration": vlm_service.vlm_node_config.get("cool_duration", 0),
            "sample_interval": vlm_service.vlm_node_config.get("sample_interval", 60.0),
            "start_mode": vlm_service.vlm_node_config.get("start_mode", "Start with Both"),
            "data_labels": vlm_service.vlm_node_config.get("data_labels", ["Temp 1", "Temp 2", "Temp 3", "Temp 4", "Temp 5", "Temp 6"]),
        }
    }

@router.get("/vlm/models", summary="List models from a Lab OS VLM provider")
def list_vlm_models(provider: Optional[str] = None):
    cfg = vlm_service.vlm_node_config.copy()
    pid = provider or cfg["provider"]
    if not pid:
        return {"status": "success", "models": []}
    selected = next((p for p in vlm_providers.providers(cfg) if p["id"] == pid), None)
    if selected is None:
        raise HTTPException(status_code=404, detail="Unknown VLM provider.")
    return vlm_providers.discover(selected, cfg["model_id"] if pid == cfg["provider"] else None)


@router.get("/settings/vlm", summary="Get the current VLM model and provider settings")
def get_vlm_settings():
    return vlm_providers.public_settings(vlm_service.vlm_node_config.copy())


@router.post("/settings/vlm", summary="Update Lab OS VLM providers, model or sample interval")
def update_vlm_settings(settings: VLMSettings):
    cfg = vlm_service.vlm_node_config
    def check_recording():
        if experiment_service.get_run_state().is_running and settings.model_fields_set - {"sample_interval"}:
            raise HardwareBusyError("Stop the running experiment before changing VLM providers or models.")

    try:
        with hardware_change():
            check_recording()
            snapshot = cfg.copy()
            previous = vlm_providers.providers(snapshot)
        # Model discovery can wait on a remote server. Keep hardware operations available.
        rows, selection = vlm_providers.prepare_settings(snapshot, settings, previous)
        with hardware_change():
            check_recording()
            if (any(snapshot.get(k) != cfg.get(k) for k in selection)
                    or previous != vlm_providers.providers(cfg)):
                raise HardwareBusyError("VLM settings changed during this save. Reopen the settings and try again.")
            vlm_providers.apply_settings(cfg, settings, rows, selection)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"status": "success"}

@router.post("/toggle", summary="Toggle background scheduled VLM temperature extraction experiment monitor and link power supply physical switch")
def toggle_experiment(
    request: Request,
    run: bool,
    plan_id: str = "plan_1",
    channel: str = "CH1",
    cam_id: str = "all",
    settings: Optional[ExperimentSettings] = None
):

    try:
        with hardware_change():
            if run:
                if not getattr(power_ctrl, "control_eligible", lambda: True)():
                    raise ValueError(
                        "The active DC device is manual-only; select a control-eligible supply first."
                    )
                vlm_providers.require_selected_model(vlm_service.vlm_node_config)
                result = experiment_service.start_experiment(
                    get_video_manager(), plan_id=plan_id, cam_id=cam_id, settings=settings,
                    runner="agent-classic" if request.headers.get("X-Lab-Client") in {"agent", "mcp"} else "manual",
                    channel=channel,
                )
            else:
                result = experiment_service.stop_experiment(plan_id=plan_id, channel=channel)
            broadcast_event("state_changed", {"domain": "experiment"})
            return result
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

@router.get("/batch/{folder_name}/download", summary="Download specified batch data archive")
def download_batch_zip(
    folder_name: str,
    plan_id: str = "plan_1",
    elapsed_mode: str = "independent",
    db: Session = Depends(get_db)
):
    if ".." in folder_name or "/" in folder_name or "\\" in folder_name:
        raise HTTPException(status_code=400, detail="Invalid folder path")
    if ".." in plan_id or "/" in plan_id or "\\" in plan_id:
        raise HTTPException(status_code=400, detail="Invalid plan id")

    target_dir = os.path.join(DATA_DIR, plan_id, folder_name)

    if not os.path.exists(target_dir):
        found = False
        if os.path.exists(DATA_DIR):
            for plan_folder in os.listdir(DATA_DIR):
                possible_path = os.path.join(DATA_DIR, plan_folder, folder_name)
                if os.path.isdir(possible_path):
                    target_dir = possible_path
                    found = True
                    break
        if not found:
            raise HTTPException(status_code=404, detail=f"Batch folder not found: {target_dir}")

    columns = []
    try:
        plan = find_best_matching_plan(db, plan_id)
        if plan:
            params = json.loads(plan.parameters) if plan.parameters else {}
            columns = params.get("columns", [])
    except Exception:
        columns = []

    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for root, _, files in os.walk(target_dir):
            for file in files:
                file_path = os.path.join(root, file)
                arcname = os.path.relpath(file_path, target_dir)

                if file.endswith('.csv'):
                    try:
                        with open(file_path, mode='r', encoding='utf-8-sig') as f:
                            reader = csv.reader(f)
                            rows = list(reader)

                        if rows and len(rows) > 1:
                            header = rows[0]
                            elapsed_idx = 1
                            for idx, col in enumerate(header):
                                if col.strip().lower() == 'elapsed':
                                    elapsed_idx = idx
                                    break

                            if elapsed_mode == "independent":

                                start_sec = parse_elapsed_sec(rows[1][elapsed_idx])

                                interval = 0
                                if len(rows) > 2:
                                    interval = parse_elapsed_sec(rows[2][elapsed_idx]) - parse_elapsed_sec(rows[1][elapsed_idx])
                                new_rows = [header]
                                for row in rows[1:]:
                                    if elapsed_idx < len(row):
                                        cur_sec = parse_elapsed_sec(row[elapsed_idx])
                                        row[elapsed_idx] = format_elapsed_str(cur_sec - start_sec, interval)
                                    new_rows.append(row)
                            else:

                                new_rows = rows

                            if columns:
                                new_rows = filter_csv_columns(new_rows, columns)

                            out = io.StringIO()
                            writer = csv.writer(out)
                            writer.writerows(new_rows)
                            zip_file.writestr(arcname, out.getvalue().encode('utf-8-sig'))
                            continue
                    except Exception as e:
                        print(f"Failed to process single batch dynamic CSV: {e}")

                zip_file.write(file_path, arcname)

    zip_buffer.seek(0)

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename={folder_name}.zip",
            "Access-Control-Expose-Headers": "Content-Disposition"
        }
    )

@router.delete("/batch/{folder_name}", summary="Delete batch and its physical data folder")
def delete_batch_folder(folder_name: str, plan_id: str = "plan_1"):
    if ".." in folder_name or "/" in folder_name or "\\" in folder_name:
        raise HTTPException(status_code=400, detail="Invalid folder path")
    if ".." in plan_id or "/" in plan_id or "\\" in plan_id:
        raise HTTPException(status_code=400, detail="Invalid plan id")

    target_dir = os.path.join(DATA_DIR, plan_id, folder_name)

    if not os.path.exists(target_dir):
        found = False
        if os.path.exists(DATA_DIR):
            for plan_folder in os.listdir(DATA_DIR):
                possible_path = os.path.join(DATA_DIR, plan_folder, folder_name)
                if os.path.isdir(possible_path):
                    target_dir = possible_path
                    found = True
                    break
        if not found:
            raise HTTPException(status_code=404, detail="Batch folder not found")

    try:
        shutil.rmtree(target_dir)
        return {"status": "success", "message": f"Batch folder {folder_name} deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete disk files: {str(e)}")
