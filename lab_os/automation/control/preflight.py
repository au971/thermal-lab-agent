"""Synchronous preflight: camera freshness and ambient temperature."""

import statistics

from automation.control import reporting as rp
from automation.control import runtime as rt


def _preflight(cfg):
    """Synchronous checks before starting the thread: camera + initial temp."""
    cam_id = cfg["cam_id"]
    video_manager = rt.get_video_manager()
    rt._check_start_cancelled()
    try:
        if video_manager.toggle_stream(cam_id, True):
            rt.broadcast_event("state_changed", {"domain": "video"})
    except Exception as e:
        print(f"[TempControl] camera start failed: {e}")
    deadline = rt.time.time() + 20
    while rt.time.time() < deadline:
        rt._check_start_cancelled()
        frames = video_manager.get_all_current_frames()
        if frames.get(cam_id) is not None:
            try:
                ts = video_manager.get_frame_ts(cam_id)
            except AttributeError:
                ts = None
            # A stream that was just enabled replays its last buffer first;
            # wait for a frame that was actually captured recently.
            if ts is None or rt.time.time() - ts < 1.5:
                break
        rt.time.sleep(0.3)
    else:
        raise RuntimeError(
            f"Camera {cam_id} has no fresh frame; check that it is online and streaming"
        )

    vals = []
    for _ in range(6):
        rt._check_start_cancelled()
        t = rt._read_temp(video_manager, cam_id, samples=1)
        rp._show_temperature(t)
        if t is not None:
            vals.append(t)
        rt._stop_event.wait(1.0)
    rt._check_start_cancelled()
    if len(vals) < 2:
        vlm_err = rp.get_last_vlm_error()
        detail = f"VLM error: {vlm_err}" if vlm_err else "the camera stream may still be starting"
        raise RuntimeError(
            f"Camera {cam_id} produced no readable temperature yet ({detail}); "
            f"retry the same call in a few seconds"
        )
    ambient = statistics.median(vals)
    if ambient >= cfg["target_c"] - 1.0:
        raise RuntimeError(
            f"Current temperature {ambient:.1f} °C is already at/above target {cfg['target_c']:.1f} °C"
        )
    if ambient > cfg["max_temp_c"] - 2.0:
        raise RuntimeError("Initial temperature too close to the safety limit")
    return ambient
