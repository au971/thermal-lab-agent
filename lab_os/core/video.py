"""6-camera video matrix (OpenCV): per-camera capture threads, atomic snapshots."""

import cv2
import time
import threading
import platform

from config import get

CAMERA_REGISTRY = get("camera_sources", {
    "cam1": 0,
    "cam2": 1,
    "cam3": 2,
    "cam4": 3,
    "cam5": 4,
    "cam6": 5,
})

# A probe must never open a camera that the VideoMatrixManager is already
# streaming. On Windows/UVC a second VideoCapture on the same device can black
# out the first stream. This lock also serializes probe with toggle_stream.
_probe_lock = threading.Lock()

class VideoMatrixManager:
    def __init__(self):

        self.frames = {}

        self.frame_ts = {}

        self.active_statuses = {}

        self.lock = threading.Lock()

    def video_capture_worker(self, cam_id: str, source):

        if isinstance(source, str) and source.isdigit():
            source = int(source)

        if isinstance(source, int):
            if platform.system() == "Windows":
                cap = cv2.VideoCapture(source, cv2.CAP_DSHOW)
            else:
                cap = cv2.VideoCapture(source)

        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        if not cap.isOpened():
            print(f"[Video Engine] Cannot open hardware channel: {cam_id} (Source: {source}), staying offline")
            cap.release()
            self.active_statuses[cam_id] = False
            return

        print(f"[Video Engine] Camera {cam_id} opened (source: {source})")

        # Optional per-camera capture format (lower USB bandwidth, e.g. 1080p MJPG).
        fmt = (get("camera_format", {}) or {}).get(cam_id)
        if fmt:
            try:
                if fmt.get("fourcc"):
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*str(fmt["fourcc"])))
                if fmt.get("width"):
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(fmt["width"]))
                if fmt.get("height"):
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(fmt["height"]))
                if fmt.get("fps"):
                    cap.set(cv2.CAP_PROP_FPS, int(fmt["fps"]))
                actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                actual_fps = cap.get(cv2.CAP_PROP_FPS)
                print(f"[Video Engine] {cam_id} format requested {fmt}; actual {actual_w}x{actual_h} @ {actual_fps} fps")
            except Exception as e:
                print(f"[Video Engine] {cam_id} format setting failed: {e}")

        consecutive_failures = 0
        while self.active_statuses.get(cam_id, False):
            ret, frame = cap.read()
            if ret and frame is not None:
                consecutive_failures = 0
                with self.lock:
                    self.frames[cam_id] = frame
                    self.frame_ts[cam_id] = time.time()
            else:
                consecutive_failures += 1

                if consecutive_failures > 50:
                    print(f"[Video Engine] Camera {cam_id} signal lost, thread sleeping")
                    break
                time.sleep(0.01)

        cap.release()
        with self.lock:
            if cam_id in self.frames:
                del self.frames[cam_id]
            self.frame_ts.pop(cam_id, None)
        self.active_statuses[cam_id] = False
        print(f"[Video Engine] Camera {cam_id} stopped")

    def get_frame_ts(self, cam_id: str):

        with self.lock:
            return self.frame_ts.get(cam_id)

    def toggle_stream(self, cam_id: str, run: bool):

        if cam_id not in CAMERA_REGISTRY:

            return False

        with _probe_lock:
            if run:
                if not self.active_statuses.get(cam_id, False):
                    self.active_statuses[cam_id] = True
                    source = CAMERA_REGISTRY[cam_id]
                    t = threading.Thread(
                        target=self.video_capture_worker,
                        args=(cam_id, source),
                        daemon=True
                    )
                    t.start()
            else:
                self.active_statuses[cam_id] = False
        return True

    def get_frame(self, cam_id: str):

        with self.lock:
            return self.frames.get(cam_id, None)

    def get_all_current_frames(self):

        with self.lock:

            refs = dict(self.frames)
        return {
            cid: (frame.copy() if frame is not None else None)
            for cid, frame in refs.items()
        }

_matrix_manager = None

def get_video_manager():
    global _matrix_manager
    if _matrix_manager is None:
        _matrix_manager = VideoMatrixManager()
    return _matrix_manager

def get_display_frame(cam_id: str):

    manager = get_video_manager()
    frame = manager.get_frame(cam_id)

    if frame is None:
        return None

    ret, jpeg = cv2.imencode('.jpg', frame)
    if not ret:
        return None

    return (b'--frame\r\n'
           b'Content-Type: image/jpeg\r\n\r\n' + jpeg.tobytes() + b'\r\n')

def probe_cameras(manager=None):
    """Return which cameras are available without disturbing active streams.

    A camera that the VideoMatrixManager is already streaming is reported
    online without opening a second VideoCapture. Opening the same UVC device
    twice on Windows blacks out the existing stream and can stop its worker.
    Only cameras that are not streaming are opened/checked/released.
    """
    manager = manager or get_video_manager()
    result = {}
    with _probe_lock:
        for cam_id, source in CAMERA_REGISTRY.items():
            try:
                active = bool(manager.active_statuses.get(cam_id, False))
                fresh_frame = False
                try:
                    frame = manager.get_frame(cam_id)
                    ts = manager.get_frame_ts(cam_id)
                    fresh_frame = frame is not None and ts is not None and time.time() - ts < 2.0
                except Exception:
                    pass
                if active or fresh_frame:
                    result[cam_id] = True
                    continue

                if isinstance(source, str) and source.isdigit():
                    source = int(source)
                if isinstance(source, int) and platform.system() == "Windows":
                    cap = cv2.VideoCapture(source, cv2.CAP_DSHOW)
                else:
                    cap = cv2.VideoCapture(source)
                result[cam_id] = cap.isOpened()
                cap.release()
            except Exception:
                result[cam_id] = False
    return result