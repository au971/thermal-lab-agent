"""Lab OS VLM read and monitor-session API.

The automation controller is a client of the read API only; the monitor is the
Lab OS-owned observation/recording owner (plan/chart/snapshots).
"""

from typing import Optional
import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from core.events import broadcast_event

from core.video import get_video_manager
from services import vlm_monitor_service as monitors
from services import vlm_service, vlm_providers
from services.vlm_service import read_camera_temperature

router = APIRouter(prefix="/api/vlm", tags=["VLM"])


class VlmReadRequest(BaseModel):
    cam_id: str
    width: int = 960
    samples: int = 1
    track_freeze: bool = True


class LoopSampleRequest(BaseModel):
    cam_id: str
    batch_id: str
    elapsed_sec: float
    plan_id: Optional[str] = None
    heat_sec: Optional[float] = None
    cool_sec: Optional[float] = None
    current_volt: float = 0.0
    current_curr: float = 0.0
    sample_time: Optional[str] = None


@router.post("/record-sample", summary="Record one loop sample without owning the monitor flag")
def record_loop_sample(req: LoopSampleRequest):
    """Record a loop sample through Lab OS without starting the monitor.

    The caller supplies plan_id/cam/batch/elapsed; the Lab OS VLM pipeline
    still owns frame grabs, OCR, snapshots and telemetry writing. The
    autonomous loop makes the same call in-process (``services.loop_io``).
    Unlike the monitor (``monitors.start_monitor``) this does not take the
    single ``is_running`` flag and accepts a free-form plan id.
    """
    sample_time = None
    if req.sample_time:
        try:
            sample_time = datetime.datetime.fromisoformat(req.sample_time)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="sample_time must be ISO-8601") from exc
    try:
        vlm_service.analyze_current_frame_temperature(
            get_video_manager(), req.plan_id or req.batch_id, req.cam_id,
            req.batch_id, req.elapsed_sec,
            heat_sec=req.heat_sec, cool_sec=req.cool_sec,
            current_volt=req.current_volt, current_curr=req.current_curr,
            sample_time=sample_time,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"status": "recorded", "batch_id": req.batch_id, "cam_id": req.cam_id}


@router.post("/read", summary="Read one camera temperature through Lab OS VLM")
def vlm_read(req: VlmReadRequest):
    try:
        vlm_providers.require_selected_model(vlm_service.vlm_node_config)
        return read_camera_temperature(
            get_video_manager(),
            req.cam_id,
            width=req.width,
            samples=req.samples,
            track_freeze=req.track_freeze,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/monitor/stop", summary="Stop the Lab OS VLM monitor (never touches PSU/laser)")
def stop_monitor():
    result = monitors.stop_monitor()
    broadcast_event("state_changed", {"domain": "experiment"})
    return result

