"""Display-only observations for one monitor batch, ordered by frame capture."""

import math
import threading
import time


class MonitorReadings:
    def __init__(self, batch_id):
        self.batch_id = batch_id
        self._cameras = {}
        self._max_age = 10.0
        self._lock = threading.Lock()

    def begin_sample(self, cameras, interval):
        with self._lock:
            stamp = time.monotonic()
            # The REST probe and the recording monitor can use different clocks.
            self._max_age = max(10.0, 2 * interval)
            self._cameras = {
                camera: self._cameras.get(camera, (stamp, None)) for camera in cameras
            }
            return stamp

    def record(self, camera, stamp, value):
        with self._lock:
            current = self._cameras.get(camera)
            if current is not None and stamp >= current[0]:
                self._cameras[camera] = (stamp, value if value is not None and math.isfinite(value) else None)

    def snapshot(self):
        # Allow another sample period for OCR. A stalled worker must not
        # leave its last successful measurement on screen indefinitely.
        with self._lock:
            oldest = time.monotonic() - self._max_age
            return {camera: value if stamp >= oldest else None
                    for camera, (stamp, value) in self._cameras.items()}
