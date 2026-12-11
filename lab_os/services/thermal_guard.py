"""Over-temperature trip, independent of whichever run is (or is not) in control.

Every VLM temperature reading is published on the ``temperature`` bus topic.
When one camera reports ``>= limit`` on ``TRIP_CONSECUTIVE`` readings in a
row, the guard cuts every DC output, turns the 808 nm laser off, closes the
Jasper shutter and ends every device lease, then tells the UI (toast) and the
agent (``safety_trip`` event). The limit is ``safety_max_temp_c`` (default
100 degC). Below the limit a camera's streak resets.
"""

from __future__ import annotations

import threading
import time

from config import get as get_config
from core import events

TOPIC = "temperature"
TRIP_CONSECUTIVE = 2

_lock = threading.Lock()
_streaks: dict[str, int] = {}
_token = None
_last_trip: dict | None = None


def limit_c() -> float:
    return float(get_config("safety_max_temp_c", 100.0))


def publish_reading(cam_id, temp_c, source="vlm") -> None:
    """Called by the VLM layer for every reading (valid or not). Never raises."""
    try:
        events.publish(TOPIC, {"cam_id": str(cam_id), "temp_c": temp_c, "source": source})
    except Exception:  # noqa: BLE001 - the reader must never fail because of the guard
        pass


def _on_reading(_topic, payload) -> None:
    cam_id = str((payload or {}).get("cam_id") or "")
    temp = (payload or {}).get("temp_c")
    if not cam_id or temp is None:
        return  # an invalid reading neither trips nor clears the streak
    try:
        temp = float(temp)
    except (TypeError, ValueError):
        return
    limit = limit_c()
    with _lock:
        if temp < limit:
            _streaks[cam_id] = 0
            return
        _streaks[cam_id] = _streaks.get(cam_id, 0) + 1
        if _streaks[cam_id] < TRIP_CONSECUTIVE:
            return
        _streaks[cam_id] = 0
    # The publisher is a VLM worker thread; do the (serial) shutdown elsewhere.
    threading.Thread(target=trip, args=(cam_id, temp, limit), daemon=True,
                     name="thermal-guard-trip").start()


def _cut_everything() -> dict:
    from core.jasper_controller import jasper_ctrl  # noqa: PLC0415
    from core.laser_controller import laser_ctrl  # noqa: PLC0415
    from core.power_supply import power_ctrl  # noqa: PLC0415

    actions = {}
    for channel in ("CH1", "CH2"):
        try:
            power_ctrl.cut_output(channel)
            actions[f"dc:{channel}"] = "off"
        except Exception as exc:  # noqa: BLE001
            actions[f"dc:{channel}"] = f"failed: {exc}"
    for name, action in (("laser:808", laser_ctrl.turn_off), ("laser:jasper", jasper_ctrl.close_shutter)):
        try:
            action()
            actions[name] = "off"
        except Exception as exc:  # noqa: BLE001
            actions[name] = f"failed: {exc}"
    return actions


def trip(cam_id, temp_c, limit) -> dict:
    """Shut every actuator down and revoke every lease."""
    global _last_trip
    from services import leases  # noqa: PLC0415

    actions = _cut_everything()
    revoked = []
    for lease in leases.list_leases():
        try:
            revoked.append(leases.force_release(lease["resource"], actor="thermal guard"))
        except KeyError:
            pass
    record = {
        "cam_id": cam_id, "temp_c": temp_c, "limit_c": limit,
        "consecutive": TRIP_CONSECUTIVE, "actions": actions,
        "revoked": [item["resource"] for item in revoked],
        "owners": sorted({str(item.get("owner")) for item in revoked if item.get("owner")}),
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _last_trip = record
    print(f"[ThermalGuard] TRIP {cam_id} {temp_c:.1f} °C >= {limit:.1f} °C: {actions}")
    try:
        events.broadcast_event("show_system_toast", {
            "type": "error",
            "message": f"Over-temperature: {cam_id} read {temp_c:.1f} °C (limit {limit:.0f} °C). "
                       "All outputs were switched off.",
        })
        events.broadcast_event("state_changed", {"domain": "safety"})
    except Exception as exc:  # noqa: BLE001
        print(f"[ThermalGuard] broadcast failed: {exc}")
    try:
        from services import agent_events  # noqa: PLC0415
        agent_events.publish("safety_trip", record)
    except Exception as exc:  # noqa: BLE001
        print(f"[ThermalGuard] agent event failed: {exc}")
    return record


def last_trip():
    return _last_trip


def start() -> None:
    global _token
    if _token is None:
        _token = events.subscribe(TOPIC, _on_reading)


def stop() -> None:
    global _token
    if _token is not None:
        events.unsubscribe(_token)
        _token = None
    with _lock:
        _streaks.clear()
