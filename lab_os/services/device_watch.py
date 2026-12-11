"""Device connection watcher: turns connect/disconnect into agent events.

The hardware drivers already run their own hotplug threads and safety
shutdowns; this module only observes them. Every ``POLL_SEC`` it reads each
device's in-memory connection flag (no I/O on the instrument) and, on a change,
publishes ``device_offline`` / ``device_online`` to the agent event queue. The
event names the run that holds the device's lease, so it reaches that run's
chat session; with no holder it lands in the inbox.

Cameras are not watched: their "connected" flag is the stream switch, which
the operator turns on and off on purpose.
"""

from __future__ import annotations

import threading
import time

POLL_SEC = 3.0

_thread: threading.Thread | None = None
_stop = threading.Event()
_last: dict[str, bool] = {}


def connection_states():
    """``{device_id: connected}`` for power supplies and lasers, without I/O."""
    states = {}
    try:
        from core.power_supply import power_ctrl  # noqa: PLC0415

        for device in power_ctrl.get_devices():
            states[str(device["id"])] = bool(device.get("connected"))
    except Exception as exc:  # noqa: BLE001 - a missing driver is not a disconnect
        print(f"[Device watch] power devices unavailable: {exc}")
    try:
        from devices.service import get_registry  # noqa: PLC0415

        for adapter in get_registry().all():
            if adapter.kind != "laser":
                continue
            try:
                states[adapter.device_id] = bool(adapter.health().get("connected"))
            except Exception:  # noqa: BLE001
                states[adapter.device_id] = False
    except Exception as exc:  # noqa: BLE001
        print(f"[Device watch] laser devices unavailable: {exc}")
    return states


def _holder(device_id):
    """The lease owning ``device_id`` (``{owner, resource}``) or None."""
    try:
        from services import leases  # noqa: PLC0415

        for lease in leases.list_leases():
            parts = str(lease.get("resource") or "").split(":")
            if len(parts) >= 2 and parts[1] == device_id:
                return lease
            if lease.get("resource") == device_id:
                return lease
    except Exception:  # noqa: BLE001
        pass
    return None


def check_once(states=None):
    """Compare with the last observation and publish one event per change.

    The first observation of a device only records its state. Returns the
    events published.
    """
    from services import agent_events  # noqa: PLC0415

    states = connection_states() if states is None else states
    published = []
    for device_id, connected in states.items():
        previous = _last.get(device_id)
        _last[device_id] = connected
        if previous is None or previous == connected:
            continue
        holder = _holder(device_id) or {}
        payload = {
            "device_id": device_id,
            "connected": connected,
            "owner": holder.get("owner"),
            "resource": holder.get("resource"),
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "evidence": {"previous": previous, "current": connected},
        }
        kind = "device_online" if connected else "device_offline"
        try:
            published.append(agent_events.publish(kind, payload))
        except Exception as exc:  # noqa: BLE001
            print(f"[Device watch] could not publish {kind} for {device_id}: {exc}")
    return published


def reset():
    _last.clear()


def _loop():
    while not _stop.wait(POLL_SEC):
        try:
            check_once()
        except Exception as exc:  # noqa: BLE001 - the watcher never dies
            print(f"[Device watch] check failed: {exc}")


def start():
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="device-watch", daemon=True)
    _thread.start()


def stop():
    _stop.set()
