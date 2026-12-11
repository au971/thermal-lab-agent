"""Unified observation health for the lab harness.

The camera/VLM/chart state is not a UI concern: a campaign must be able to ask
whether the observation plane is healthy before and during a run. This module
is read-only and intentionally does not call the VLM; it reports the latest
monitor reading, frame age, provider configuration, and chart continuity.
"""

import csv
import os
import time
from pathlib import Path

from core.video import get_video_manager
from services import experiment_service, vlm_monitor_service, vlm_service


DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "collected_data")


def _camera_health(cam_id, active_run=False):
    manager = get_video_manager()
    statuses = getattr(manager, "active_statuses", {}) or {}
    streaming = bool(statuses.get(cam_id, False))
    timestamp = manager.get_frame_ts(cam_id)
    age = max(0.0, time.time() - float(timestamp)) if timestamp else None
    frame = manager.get_frame(cam_id) if streaming else None
    reasons = []
    if not streaming and active_run:
        reasons.append(f"{cam_id} is not streaming")
    elif streaming and frame is None:
        reasons.append(f"{cam_id} has no frame")
    elif streaming and age is not None and age > 10:
        reasons.append(f"{cam_id} frame is {age:.1f}s old")
    return {
        "cam_id": cam_id,
        "connected": streaming,
        "streaming": streaming,
        "has_frame": frame is not None,
        "frame_age_sec": round(age, 3) if age is not None else None,
        "reasons": reasons,
    }


def _vlm_health(cam_id, active_run=False):
    config = getattr(vlm_service, "vlm_node_config", {}) or {}
    readouts = {}
    try:
        readouts = experiment_service.get_live_temperatures() or {}
    except Exception:
        readouts = {}
    value = readouts.get(cam_id)
    last_error = None
    try:
        last_error = vlm_service.get_last_vlm_error()
    except Exception:
        pass
    configured = bool(config.get("provider") and config.get("model_id"))
    reasons = []
    if not configured:
        reasons.append("VLM provider/model is not configured")
    elif active_run and value is None:
        reasons.append(
            f"last VLM error: {last_error}" if last_error
            else "VLM has no valid temperature reading yet"
        )
    return {
        "configured": configured,
        "provider": config.get("provider"),
        "model": config.get("model_id"),
        "base_url": config.get("base_url"),
        "last_read_c": value,
        "valid": value is not None,
        "last_error": last_error,
        "reasons": reasons,
    }


def _parse_target_csv(path):
    rows = []
    try:
        with Path(path).open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                try:
                    elapsed = float(row.get("elapsed_s"))
                    temperature = float(row.get("temp_c"))
                except (TypeError, ValueError):
                    continue
                valid = str(row.get("valid_temperature", "1")) == "1"
                rows.append((elapsed, temperature, valid))
    except OSError:
        return []
    return rows


def _chart_health(run_id, monitor, cam_id):
    if not run_id:
        return {"available": False, "checked": False, "reasons": []}
    target = Path(DATA_DIR) / "temp_control" / run_id / "samples.csv"
    rows = _parse_target_csv(target) if target.is_file() else []
    source = str(target) if rows else None
    if not rows and monitor.get("plan_id") and monitor.get("batch_id"):
        try:
            from database import SessionLocal
            from models import PlanDB
            with SessionLocal() as db:
                plan = db.query(PlanDB).filter(PlanDB.plan_id == monitor["plan_id"]).first()
                if plan:
                    path = Path(DATA_DIR) / plan.name / monitor["batch_id"] / f"{monitor['batch_id']}.csv"
                    if path.is_file():
                        source = str(path)
                        rows = _parse_plan_csv(path)
        except Exception:
            pass
    if not rows:
        return {"available": False, "run_id": run_id, "reasons": ["no chart samples found"]}
    elapsed = [row[0] for row in rows]
    valid = [row for row in rows if row[2] and row[1] is not None]
    sample_sec = float(monitor.get("sample_interval") or 10.0)
    gaps = []
    for previous, current in zip(elapsed, elapsed[1:]):
        if sample_sec and current - previous > sample_sec * 2.5:
            gaps.append({"from_sec": previous, "to_sec": current})
    return {
        "available": True,
        "run_id": run_id,
        "source": source,
        "sample_count": len(rows),
        "valid_count": len(valid),
        "valid_ratio": round(len(valid) / len(rows), 3) if rows else None,
        "last_elapsed_sec": elapsed[-1] if elapsed else None,
        "final_sample": {"temp_c": rows[-1][1], "valid": rows[-1][2]} if rows else None,
        "gaps": gaps[:10],
        "reasons": ["chart has sample gaps"] if gaps else [],
    }


def _parse_plan_csv(path):
    rows = []
    try:
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields = reader.fieldnames or []
            temp_fields = [field for field in fields if str(field).startswith("Data ")]
            for row in reader:
                try:
                    elapsed = float(str(row.get("Elapsed", "")).split()[0])
                except (TypeError, ValueError):
                    continue
                values = []
                for field in temp_fields:
                    try:
                        values.append(float(row[field]))
                    except (TypeError, ValueError):
                        pass
                if values:
                    rows.append((elapsed, max(values), True))
    except OSError:
        return []
    return rows


def get_health(cam_id="cam2", run_id=None):
    monitor = vlm_monitor_service.get_monitor_status()
    experiment_running = False
    try:
        experiment_running = bool(experiment_service.get_run_state().is_running)
    except Exception:
        pass
    active_run = bool(run_id or monitor.get("running") or experiment_running)
    camera = _camera_health(cam_id, active_run=active_run)
    vlm = _vlm_health(cam_id, active_run=active_run)
    chart = _chart_health(run_id, monitor, cam_id)
    reasons = []
    reasons.extend(camera["reasons"])
    reasons.extend(vlm["reasons"])
    if chart.get("reasons"):
        reasons.extend(chart["reasons"])

    blocked = False
    degraded = False
    if vlm["configured"] is False:
        blocked = True
    if camera["streaming"] and (
        not camera["has_frame"] or (camera["frame_age_sec"] or 0) > 10
    ):
        blocked = True
    if active_run and not camera["streaming"]:
        blocked = True
    if active_run and vlm["last_error"] and not vlm["valid"]:
        blocked = True
    if active_run and not monitor.get("running"):
        degraded = True
        if "monitor is not running" not in reasons:
            reasons.append("monitor is not running")
    if active_run and not vlm["valid"] and not blocked:
        degraded = True
    if chart.get("checked") and not chart.get("available"):
        degraded = True
        reasons.append("chart has no samples yet")
    if chart.get("gaps"):
        degraded = True

    overall = "blocked" if blocked else ("degraded" if degraded else "ok")
    state = "blocked" if blocked else ("running" if active_run else "idle")
    return {
        "overall": overall,
        "state": state,
        "active_run": active_run,
        "cam_id": cam_id,
        "run_id": run_id,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "camera": camera,
        "vlm": vlm,
        "monitor": monitor,
        "chart": chart,
        "reasons": reasons,
    }


def preflight(cam_id="cam2"):
    """Cheap preflight for the queue: config/provider, no hardware writes.

    An idle camera/monitor is the normal pre-run state: the run starts the
    stream. It is reported as a warning, never as degraded/blocked.
    """
    health = get_health(cam_id)
    if health["overall"] == "blocked":
        return health
    if not health["camera"]["streaming"]:
        health.setdefault("warnings", []).append(
            "camera is idle; the run will start its stream"
        )
    return health
