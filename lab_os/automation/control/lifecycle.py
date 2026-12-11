"""Owned run lifecycle: reserve hardware, start, and release on exit."""

import datetime
import threading

from automation.control import reporting as rp
from automation.control import runtime as rt
from services.hardware_ownership import (
    check_dc_idle,
    release_temperature_hardware,
    reserve_temperature_hardware,
)


def _lease_owner(cfg, observer=None):
    """Child runs of a protocol share the protocol's leases (same owner)."""
    if cfg.get("lease_owner"):
        return str(cfg["lease_owner"])
    if observer is not None and getattr(observer, "run_id", None):
        plan = getattr(observer, "plan", None) or {}
        return f"run:{plan.get('parent_run_id') or observer.run_id}"
    return None


def _start_owned_run(start, cfg, observer=None):
    cam_id = str(cfg.get("cam_id") or "").strip()
    if cam_id not in [f"cam{i}" for i in range(1, 7)]:
        raise ValueError("cam_id must be one of cam1..cam6")

    channel = str(cfg.get("channel") or "CH1")
    owner = reserve_temperature_hardware(cam_id, channel, owner=_lease_owner(cfg, observer),
                                         device_id=rt.power_ctrl.active)
    try:
        with rt._lock:
            rt._stop_event.clear()
            rp._show_temperature(None)
            rt._state.update(running=True, phase="preflight", run_id=None,
                          cam_id=cam_id, channel=channel,
                          elapsed=0.0, temp=None, power=None, recording=False,
                          durable_run_id=observer.run_id if observer else None,
                          batch_id=getattr(observer, "batch_id", None),
                          deadline=getattr(observer, "deadline", None),
                          started_at=None, finished_at=None, message="Checking devices before startup")
            if observer and observer.cancel_event.is_set():
                rt._stop_event.set()
    except BaseException:
        release_temperature_hardware(owner)
        raise

    try:
        rt.broadcast_event("state_changed", {"domain": "temp_control"})
        if observer and rt.power_ctrl.active != observer.device_id:
            raise RuntimeError("The selected power supply has changed since approval")
        rt._check_start_cancelled()
        if not check_dc_idle(rt.power_ctrl, channel):
            raise RuntimeError("DC power supply is not connected")
        if observer:
            pre_state = rt.verify_output_off(channel)
            if pre_state["state"] != "off":
                rt.power_ctrl.write_channel_params(channel, 0, 0, False)
                raise RuntimeError(
                    f"Cannot verify DC output is off before preflight (readback: {pre_state['state']})"
                )
        rt._check_start_cancelled()
        if observer:
            return start(cfg, owner, observer)
        return start(cfg, owner)
    except Exception as e:
        if observer and rt.power_ctrl.active == observer.device_id:
            observer.startup_output = rt.read_output_state(channel)
        with rt._lock:
            rt._state.update(running=False, phase="stopped", recording=False, message=str(e),
                          finished_at=datetime.datetime.now().isoformat(timespec="seconds"))
        release_temperature_hardware(owner)
        rt.broadcast_event("state_changed", {"domain": "temp_control"})
        raise


def _launch_owned_worker(controller, cfg, owner, observer=None):

    def run():
        owner.watch(threading.current_thread())
        result = None
        error = None
        try:
            result = controller(cfg, observer) if observer else controller(cfg)
        except Exception as e:
            error = str(e)
            try:
                rt.power_ctrl.write_channel_params(cfg["channel"], 0, 0, False)
            except Exception as cutoff_error:
                print(f"[TempControl] output shutdown failed: {cutoff_error}")
            with rt._lock:
                rt._state.update(running=False, phase="stopped", recording=False, message=str(e),
                              finished_at=datetime.datetime.now().isoformat(timespec="seconds"))
            print(f"[TempControl] worker failed: {e}")
        finally:
            try:
                if observer:
                    observer.finished(result, rt.verify_output_off(cfg["channel"]), error)
            finally:
                release_temperature_hardware(owner)
                rt.broadcast_event("state_changed", {"domain": "temp_control"})
            if observer and hasattr(observer, "after_release"):
                observer.after_release()

    with rt._lock:
        rt._check_start_cancelled()
        rt._thread = threading.Thread(target=run, daemon=True)
        rt._thread.start()
