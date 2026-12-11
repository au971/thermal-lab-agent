"""Camera adapter over the existing VideoMatrixManager."""
from __future__ import annotations

import time
from typing import Any

from core.video import CAMERA_REGISTRY, get_video_manager
from devices.base import Capability, DeviceAdapter


class CameraAdapter(DeviceAdapter):
    kind = "camera"
    adapter = "video_matrix"
    adapter_version = "1"

    def __init__(self, cam_id: str, manager=None):
        self.device_id = cam_id
        self.cam_id = cam_id
        self.manager = manager or get_video_manager()

    def capabilities(self):
        return [
            Capability("capture_frame", read_only=True),
            Capability("stream_toggle", modes=("on", "off")),
            Capability("stream_status", read_only=True),
        ]

    def constraints(self) -> dict:
        return {"camera_id": self.cam_id, "source": CAMERA_REGISTRY.get(self.cam_id)}

    def read_state(self) -> dict:
        ts = self.manager.get_frame_ts(self.cam_id)
        age = max(0.0, time.time() - float(ts)) if ts else None
        return {
            "connected": bool(self.manager.active_statuses.get(self.cam_id, False)),
            "streaming": bool(self.manager.active_statuses.get(self.cam_id, False)),
            "has_frame": self.manager.get_frame(self.cam_id) is not None,
            "frame_age_sec": round(age, 3) if age is not None else None,
        }

    def health(self) -> dict:
        state = self.read_state()
        return {"connected": bool(state.get("connected")), "frame_age_sec": state.get("frame_age_sec")}

    def apply(self, command: str, **kwargs: Any) -> dict:
        if command == "stream_toggle":
            should_run = bool(kwargs.get("run", kwargs.get("on", True)))
            ok = self.manager.toggle_stream(self.cam_id, should_run)
            return {"status": "ok" if ok else "failed", "camera_id": self.cam_id, "running": should_run}
        raise ValueError(f"{self.device_id} does not support command '{command}'")

    def stop(self) -> dict:
        # Cameras are passive; leaving the stream state to the run owner avoids
        # killing the image the monitor still needs.
        return {"status": "noop", "device_id": self.device_id}
