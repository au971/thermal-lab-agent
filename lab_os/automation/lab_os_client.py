"""The controller's door to the Lab OS VLM read and monitor.

The controller runs inside the backend process, so these are direct calls into
the Lab OS services, not HTTP requests to itself. They keep what the HTTP
routes guaranteed, so the controller sees the same behaviour:

- the same checks first (a VLM model must be selected) and the same state
  broadcast after the monitor starts or stops;
- every failure, including a timeout, raises ``LabOsApiError`` (the
  controller's failed-reading detection depends on that);
- the same time limits as the old client: 30 s for a read, 15 s to start or
  stop the monitor, 10 s for its status. A call that runs past its limit is
  reported as failed while it finishes in the background, as a server-side
  request used to.

The controller must not import services.vlm_service internals or write plan
rows: it reads a fresh temperature and only starts/stops the Lab OS monitor
for recording. The services are imported lazily, inside each call.
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

READ_TIMEOUT_SEC = 30
MONITOR_TIMEOUT_SEC = 15
STATUS_TIMEOUT_SEC = 10

_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lab-os-call")


class LabOsApiError(RuntimeError):
    pass


def _call(name, fn, timeout):
    try:
        return _pool.submit(fn).result(timeout=timeout)
    except FutureTimeout as exc:
        raise LabOsApiError(f"Lab OS {name} timed out after {timeout} s") from exc
    except LabOsApiError:
        raise
    except ValueError as exc:  # the routes answered 400
        raise LabOsApiError(f"Lab OS {name} failed (400): {exc}") from exc
    except RuntimeError as exc:  # the monitor route answered 409
        raise LabOsApiError(f"Lab OS {name} failed (409): {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - anything else was a 500
        raise LabOsApiError(f"Lab OS {name} failed: {exc}") from exc


class LabOsClient:
    def read_vlm(self, cam_id, width=960, samples=1, track_freeze=True):
        def run():
            from core.video import get_video_manager  # noqa: PLC0415
            from services import vlm_providers, vlm_service  # noqa: PLC0415
            vlm_providers.require_selected_model(vlm_service.vlm_node_config)
            return vlm_service.read_camera_temperature(
                get_video_manager(), str(cam_id), width=int(width),
                samples=int(samples), track_freeze=bool(track_freeze))
        return _call("VLM read", run, READ_TIMEOUT_SEC)

    def start_monitor(self, cam_id, plan_id=None, sample_sec=10.0,
                      heat_sec=0.0, cool_sec=0.0, start_mode="Agent Control"):
        def run():
            from core.events import broadcast_event  # noqa: PLC0415
            from services import vlm_monitor_service, vlm_providers, vlm_service  # noqa: PLC0415
            vlm_providers.require_selected_model(vlm_service.vlm_node_config)
            result = vlm_monitor_service.start_monitor(
                cam_id=str(cam_id), plan_id=None if plan_id is None else str(plan_id),
                sample_sec=float(sample_sec), heat_sec=float(heat_sec),
                cool_sec=float(cool_sec), start_mode=str(start_mode))
            broadcast_event("state_changed", {"domain": "experiment"})
            return result
        return _call("monitor start", run, MONITOR_TIMEOUT_SEC)

    def stop_monitor(self):
        def run():
            from core.events import broadcast_event  # noqa: PLC0415
            from services import vlm_monitor_service  # noqa: PLC0415
            result = vlm_monitor_service.stop_monitor()
            broadcast_event("state_changed", {"domain": "experiment"})
            return result
        return _call("monitor stop", run, MONITOR_TIMEOUT_SEC)

    def monitor_status(self):
        def run():
            from services import vlm_monitor_service  # noqa: PLC0415
            return vlm_monitor_service.get_monitor_status()
        return _call("monitor status", run, STATUS_TIMEOUT_SEC)


client = LabOsClient()
