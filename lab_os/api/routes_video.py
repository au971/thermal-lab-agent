"""Camera video stream endpoints."""

import time
import numpy as np
import cv2
from fastapi import APIRouter, HTTPException, Response, Query
from fastapi.responses import StreamingResponse

from core.video import CAMERA_REGISTRY, get_video_manager, get_display_frame, probe_cameras
from config import get, set_config
from services.hardware_ownership import HardwareBusyError, hardware_change

router = APIRouter(prefix="/api/video", tags=["Video"])

@router.get("/status", summary="The configured cameras and each one's stream on/off state")
async def video_status():
    """``cameras`` is the ``camera_sources`` config (the UI shows only these)."""
    manager = get_video_manager()
    cam_ids = list(CAMERA_REGISTRY)
    streams = {cam_id: bool(manager.active_statuses.get(cam_id, False)) for cam_id in cam_ids}
    return {"status": "success", "cameras": cam_ids, "streams": streams}

@router.get("/probe", summary="Probe which cameras are physically connected")
def video_probe():
    try:
        with hardware_change():
            return {"status": "success", "connected": probe_cameras()}
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

@router.get("/toggle")
def toggle_video(cam_id: str, run: bool):

    try:
        with hardware_change(camera=cam_id):
            success = get_video_manager().toggle_stream(cam_id, run)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    if not success:
        return {
            "status": "ignored",
            "cam_id": cam_id,
            "detail": f"Camera [{cam_id}] not configured or offline in backend. Ignored."
        }

    return {"status": "success", "cam_id": cam_id, "run": run}

@router.get("/rotations", summary="Get each camera's rotation for the VLM")
def get_cam_rotations():
    return {"status": "success", "rotations": get("cam_rotation", {}) or {}}

@router.post("/rotation", summary="Set a camera's rotation (0/90/180/270)")
def set_cam_rotation(cam_id: str, rotation: int):
    rotation = int(rotation) % 360
    rotation = int(round(rotation / 90.0)) * 90 % 360
    try:
        with hardware_change(camera=cam_id):
            rotations = dict(get("cam_rotation", {}) or {})
            rotations[cam_id] = rotation
            set_config("cam_rotation", rotations)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"status": "success", "cam_id": cam_id, "rotation": rotation}

@router.get("/names", summary="Get each camera's display name")
def get_cam_names():
    return {"status": "success", "names": get("cam_names", {}) or {}}

@router.post("/name", summary="Set a camera's display name")
def set_cam_name(cam_id: str, name: str):
    names = dict(get("cam_names", {}) or {})
    names[cam_id] = name
    set_config("cam_names", names)
    return {"status": "success", "cam_id": cam_id, "name": name}

@router.get("/units", summary="Get each camera's telemetry unit")
def get_cam_units():
    return {"status": "success", "units": get("cam_units", {}) or {}}

@router.post("/unit", summary="Set a camera's telemetry unit")
def set_cam_unit(cam_id: str, unit: str):
    units = dict(get("cam_units", {}) or {})
    units[cam_id] = unit
    set_config("cam_units", units)
    return {"status": "success", "cam_id": cam_id, "unit": unit}

def generate_matrix_stream_chunks(cam_id: str):

    manager = get_video_manager()

    waited = 0.0
    while not manager.active_statuses.get(cam_id, False):
        if waited >= 10.0:
            return
        time.sleep(0.1)
        waited += 0.1

    while manager.active_statuses.get(cam_id, False):
        chunk = get_display_frame(cam_id)

        if chunk is not None:
            yield chunk
            time.sleep(0.033)
        else:

            time.sleep(0.1)

@router.get("/stream/{cam_id}")
async def video_stream(cam_id: str):

    return StreamingResponse(
        generate_matrix_stream_chunks(cam_id),
        media_type="multipart/x-mixed-replace; boundary=frame"
    )

@router.get("/frame", summary="Grab a snapshot (single or all cameras)")
def get_video_frame(
    cam_id: str = Query("all"),
    cols: int = Query(4),
    width: int = Query(0, ge=0, le=1920),
    quality: int = Query(80, ge=30, le=95),
):

    manager = get_video_manager()

    if cam_id != "all":
        frame = manager.get_frame(cam_id)
        if frame is None:
            return Response(status_code=404, content=f"Camera [{cam_id}] is offline.")

        if width and frame.shape[1] > width:
            scale = width / float(frame.shape[1])
            frame = cv2.resize(frame, (width, max(1, int(frame.shape[0] * scale))))
        ret, jpeg = cv2.imencode(
            '.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
        )
        if not ret:
            return Response(status_code=500, content="Failed to encode frame.")
        return Response(content=jpeg.tobytes(), media_type="image/jpeg")

    else:
        total_grid_count = int(cols)
        grid_rows = 2
        grid_cols = total_grid_count // grid_rows

        all_possible_cams = ["cam1", "cam2", "cam3", "cam4", "cam5", "cam6"]
        sub_w, sub_h = 640, 480

        def make_blank_canvas(text):
            canvas = np.zeros((sub_h, sub_w, 3), dtype=np.uint8)
            canvas.fill(15)
            cv2.putText(canvas, text, (150, 250), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (120, 120, 120), 2)
            return canvas

        img_list = []
        for i in range(total_grid_count):
            cid = all_possible_cams[i] if i < len(all_possible_cams) else None
            frame = manager.get_frame(cid) if cid else None
            if frame is not None:
                img = cv2.resize(frame, (sub_w, sub_h))
            else:
                img = make_blank_canvas(f"Cam {i+1} Offline")
            img_list.append(img)

        rows_images = []
        for r in range(grid_rows):
            start_idx = r * grid_cols
            end_idx = start_idx + grid_cols
            row_sub_imgs = img_list[start_idx:end_idx]

            while len(row_sub_imgs) < grid_cols:
                row_sub_imgs.append(make_blank_canvas("Offline"))

            row_img = cv2.hconcat(row_sub_imgs)
            rows_images.append(row_img)

        matrix_grid_img = cv2.vconcat(rows_images)
        if width and matrix_grid_img.shape[1] > width:
            scale = width / float(matrix_grid_img.shape[1])
            matrix_grid_img = cv2.resize(
                matrix_grid_img,
                (width, max(1, int(matrix_grid_img.shape[0] * scale))),
            )

        ret, jpeg = cv2.imencode(
            '.jpg', matrix_grid_img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
        )
        if not ret:
            return Response(status_code=500, content="Failed to encode matrix.")

        return Response(content=jpeg.tobytes(), media_type="image/jpeg")
