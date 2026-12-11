"""Plan management endpoints."""

import os
import json
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from database import get_db
from models import local_display
from services.plan_service import PlanService, find_best_matching_plan, get_plan_by_id

from schemas import PlanCreateSchema, UpdateTagsSchema, ChartLabelsSyncSchema

router = APIRouter(prefix="/api/plans", tags=["Plans & Data"])

@router.get("/{plan_identifier}/defaults", summary="Get a plan's experiment defaults")
def get_plan_defaults(plan_identifier: str, db: Session = Depends(get_db)):

    plan = find_best_matching_plan(db, plan_identifier)
    if not plan:
        raise HTTPException(status_code=404, detail=f"No matching experiment plan found: '{plan_identifier}'")
    params = json.loads(plan.parameters) if plan.parameters else {}
    return {
        "heat_duration_sec": params.get("heat_duration_sec", 0),
        "cool_duration_sec": params.get("cool_duration_sec", 0),
        "sample_interval_sec": params.get("sample_interval_sec", 60.0),
        "start_mode": params.get("start_mode", "Start VLM Only"),
        "manual_start_mode": params.get("manual_start_mode", params.get("start_mode", "Start VLM Only")),
    }

@router.post("/{plan_identifier}/defaults", summary="Save a plan's experiment defaults")
def save_plan_defaults(plan_identifier: str, payload: dict, db: Session = Depends(get_db)):

    plan = find_best_matching_plan(db, plan_identifier)
    if not plan:
        raise HTTPException(status_code=404, detail=f"No matching experiment plan found: '{plan_identifier}'")
    params = json.loads(plan.parameters) if plan.parameters else {}
    params["heat_duration_sec"] = int(payload.get("heat_duration_sec", 0) or 0)
    params["cool_duration_sec"] = int(payload.get("cool_duration_sec", 0) or 0)
    params["sample_interval_sec"] = float(payload.get("sample_interval_sec", 60.0) or 60.0)
    params.setdefault("manual_start_mode", params.get("start_mode", "Start VLM Only"))
    params["start_mode"] = str(payload.get("start_mode", "Start VLM Only"))
    if "manual_start_mode" in payload:
        mode = payload["manual_start_mode"]
        if mode not in ("Start with DC", "Start with Laser", "Start with Both", "Start VLM Only"):
            raise HTTPException(status_code=422, detail="Unknown manual device selection")
        params["manual_start_mode"] = mode
    plan.parameters = json.dumps(params)
    db.commit()
    return {"status": "success", **params}

@router.post("/{plan_identifier}/columns", summary="Save a plan's selected columns")
def save_plan_columns(plan_identifier: str, payload: dict, db: Session = Depends(get_db)):

    plan = find_best_matching_plan(db, plan_identifier)
    if not plan:
        raise HTTPException(status_code=404, detail=f"No matching experiment plan found: '{plan_identifier}'")
    params = json.loads(plan.parameters) if plan.parameters else {}
    cols = payload.get("columns", [])
    params["columns"] = list(cols) if isinstance(cols, list) else []
    plan.parameters = json.dumps(params)
    db.commit()
    return {"status": "success", "columns": params["columns"]}

def remove_tmp_file(file_path: str):
    if os.path.exists(file_path):
        try:
            os.remove(file_path)
        except Exception as e:
            print(f"Failed to clean up temp file {file_path}: {e}")

@router.get("", summary="List all plans")
def get_all_plans(db: Session = Depends(get_db)):

    plans_list = PlanService.sync_and_get_all_plans(db)
    return {"status": "success", "plans": plans_list}

@router.get("/resolve/{plan_identifier}", summary="Resolve a plan by fuzzy match")
def resolve_plan(plan_identifier: str, db: Session = Depends(get_db)):

    plan = find_best_matching_plan(db, plan_identifier)
    if not plan:
        raise HTTPException(status_code=404, detail=f"No matching experiment plan found: '{plan_identifier}'")

    tags_list = [t.strip() for t in plan.tags.split(",")] if plan.tags else []
    return {
        "status": "success",
        "plan_id": plan.plan_id,
        "name": plan.name,
        "created_by": plan.created_by,
        "created_at": local_display(plan.created_at),
        "tags": tags_list
    }

@router.post("/create", summary="Create a plan")
def create_plan(payload: PlanCreateSchema, db: Session = Depends(get_db)):
    from models import PlanDB
    requested_name = payload.name.strip()
    if db.query(PlanDB).filter(PlanDB.name == requested_name).first():
        raise HTTPException(status_code=400, detail=f"Plan name '{requested_name}' already exists")

    new_plan = PlanService.create_new_plan(
        db=db,
        name=payload.name,
        created_by=payload.created_by,
        tags=payload.tags
    )
    return {"status": "success", "id": new_plan.plan_id, "name": new_plan.name}

@router.post("/{plan_id}/rename", summary="Rename a plan")
def rename_plan(plan_id: str, new_name: str, db: Session = Depends(get_db)):

    from models import PlanDB
    new_name_stripped = new_name.strip()

    target_plan = get_plan_by_id(db, plan_id)
    if not target_plan:
        raise HTTPException(status_code=404, detail=f"Experiment plan not found: '{plan_id}'")

    existing = db.query(PlanDB).filter(PlanDB.name == new_name_stripped).first()
    if existing and existing.plan_id != target_plan.plan_id:
        raise HTTPException(status_code=400, detail=f"Plan name '{new_name_stripped}' already exists")

    updated_plan = PlanService.rename_plan(db, target_plan.plan_id, new_name)
    if not updated_plan:
        raise HTTPException(status_code=500, detail="Rename failed")

    return {"status": "success", "id": updated_plan.plan_id, "new_name": updated_plan.name}

@router.delete("/{plan_id}", summary="Delete a plan")
def delete_plan(plan_id: str, db: Session = Depends(get_db)):

    deleted_name = PlanService.delete_plan(db, plan_id)
    if not deleted_name:
        raise HTTPException(status_code=404, detail=f"Experiment plan not found: '{plan_id}'")

    return {"status": "success", "deleted_id": plan_id, "deleted_name": deleted_name}

@router.get("/{plan_id}/data", summary="Get a plan's multi-run history")
def get_plan_data(plan_id: str, summary_only: bool = False, db: Session = Depends(get_db)):

    plan = find_best_matching_plan(db, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail=f"No matching experiment plan found: '{plan_id}'")

    tags_list = [t.strip() for t in plan.tags.split(",")] if plan.tags else []

    if len(tags_list) >= 11:
        chart_config = {
            "data_labels": tags_list[0:6],
            "voltage_label": tags_list[6],
            "current_label": tags_list[7],
            "left_yaxis_label": tags_list[8],
            "elapsed_mode": tags_list[9],
            "xaxis_label": tags_list[10]
        }
    elif len(tags_list) == 10:
        chart_config = {
            "data_labels": tags_list[0:6],
            "voltage_label": tags_list[6],
            "current_label": tags_list[7],
            "left_yaxis_label": tags_list[8],
            "elapsed_mode": tags_list[9],
            "xaxis_label": "Time"
        }
    else:
        chart_config = {
            "data_labels": ["Cam 1", "Cam 2", "Cam 3", "Cam 4", "Cam 5", "Cam 6"],
            "voltage_label": "Voltage (V)",
            "current_label": "Current (A)",
            "left_yaxis_label": "Temp (°C)",
            "elapsed_mode": "independent",
            "xaxis_label": "Time"
        }

    try:
        params = json.loads(plan.parameters) if plan.parameters else {}
    except Exception:
        params = {}
    chart_config["columns"] = params.get("columns", [])

    runs_data = PlanService.parse_multi_run_csv(db, plan.plan_id)

    if summary_only and runs_data:
        summarized_runs = []
        for run in runs_data:
            points_count = len(run.get("timeline", []))
            t2_vals = run.get("t2", [])
            summarized_runs.append({
                "run_id": run.get("run_id"),
                "start_mode": run.get("start_mode"),
                "heat_duration_sec": run.get("heat_duration_sec"),
                "cool_duration_sec": run.get("cool_duration_sec"),
                "sample_interval_sec": run.get("sample_interval_sec"),
                "total_data_points": points_count,
                "time_range": [run["timeline"][0], run["timeline"][-1]] if points_count > 0 else [],
                "t2_min_max": [min(t2_vals), max(t2_vals)] if t2_vals else [],
                "voltages_summary": f"Constant {run['voltages'][0]}V" if run.get("voltages") else "0V",
                "currents_summary": f"Constant {run['currents'][0]}A" if run.get("currents") else "0A",
            })
        return {
            "status": "success",
            "plan_id": plan.plan_id,
            "plan_name": plan.name,
            "summary_mode": True,
            "runs": summarized_runs,
            "chart_config": chart_config
        }

    return {
        "status": "success",
        "plan_id": plan.plan_id,
        "plan_name": plan.name,
        "runs": runs_data or [],
        "static_dir_url": f"/static/{plan.plan_id}",
        "chart_config": chart_config
    }

@router.get("/{plan_id}/latest-run", summary="Get the latest monitor run for live charting")
def get_latest_run(plan_id: str, db: Session = Depends(get_db)):
    plan = find_best_matching_plan(db, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail=f"No matching experiment plan found: '{plan_id}'")
    try:
        params = json.loads(plan.parameters) if plan.parameters else {}
    except Exception:
        params = {}
    runs_data = PlanService.parse_multi_run_csv(db, plan.plan_id, latest_only=True)
    return {
        "status": "success",
        "plan_id": plan.plan_id,
        "plan_name": plan.name,
        "columns": params.get("columns", []),
        "run": runs_data[-1] if runs_data else None,
    }


@router.post("/{plan_id}/tags", summary="Update a plan's tags")
def update_plan_tags(plan_id: str, payload: UpdateTagsSchema, db: Session = Depends(get_db)):
    plan = find_best_matching_plan(db, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail=f"Experiment plan not found: '{plan_id}'")

    plan.tags = ",".join([t.strip() for t in payload.tags if t.strip()])
    db.commit()
    return {"status": "success", "tags": [t for t in plan.tags.split(",") if t]}

@router.post("/{plan_id}/sync-labels", summary="Sync custom chart labels to the CSV header")
def sync_chart_labels(plan_id: str, payload: ChartLabelsSyncSchema, db: Session = Depends(get_db)):
    labels_dict = payload.model_dump() if hasattr(payload, "model_dump") else payload.dict()
    success = PlanService.apply_custom_labels_to_csvs(db, plan_id, labels_dict)
    if not success:
        raise HTTPException(status_code=404, detail=f"Experiment plan '{plan_id}' not found or CSV header sync failed")

    return {"status": "success", "message": "All batch CSV physical file headers rewritten and synced"}

@router.get("/{plan_id}/export-project", summary="Export the whole plan as a ZIP")
async def export_project_folder(
    plan_id: str,
    elapsed_mode: str = "independent",
    rounds: int = None,
    whole_plan: bool = False,
    background_tasks: BackgroundTasks = BackgroundTasks(),
    db: Session = Depends(get_db)
):
    if not whole_plan and rounds is None:
        try:
            from automation.runs import service as experiment_runs  # noqa: PLC0415 - route-level composition
            latest = experiment_runs.get_latest_run()
            if latest and latest.get("kind") == "autonomous_loop":
                rounds = (latest.get("outcome") or {}).get("total_rounds") or None
        except Exception as exc:  # noqa: BLE001 - export must still work
            print(f"[Export] Could not infer loop rounds: {exc}")
    res = PlanService.pack_project_zip(db, plan_id, elapsed_mode=elapsed_mode, rounds=rounds, whole_plan=whole_plan)
    if not res:
        raise HTTPException(
            status_code=404,
            detail=f"Plan '{plan_id}' not found, or local physical folder does not exist"
        )

    actual_zip_path, folder_name = res
    background_tasks.add_task(remove_tmp_file, actual_zip_path)

    return FileResponse(
        path=actual_zip_path,
        media_type="application/zip",
        filename=f"{folder_name}.zip"
    )
