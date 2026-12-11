"""Exclusive device leases: the hardware-layer answer to "who controls this?".

A lease names a resource and its owner and carries an expiry that the owner's
heartbeat keeps pushing forward:

* ``dc:<device_id>:<channel>`` (``dc:<device_id>:*`` = the whole supply)
* ``camera:<cam_id>``
* ``laser:808`` and ``laser:jasper``
* ``device:<device_id>`` for other approved actuators (OPC UA, SiLA, drivers)

``acquire`` is all-or-nothing; the same owner acquiring again renews. A lease
whose heartbeat stopped (owner thread died, process gone) expires; the
watchdog then runs the resource's safe action (DC output off, laser off,
shutter closed) and removes it. After a backend restart every lease left in
the table belongs to a dead process and is handled the same way.

Leases live in the database so the state survives restarts and is visible at
``GET /api/leases``. The module lock serialises admission inside the backend.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

import database
from models import DeviceLeaseDB

DEFAULT_TTL_SEC = 15.0
HEARTBEAT_SEC = 5.0
WATCHDOG_INTERVAL_SEC = 1.0

RESOURCE_RE = re.compile(
    r"^(dc:[A-Za-z0-9_.:-]+:[A-Za-z0-9_*.-]+|camera:cam[1-6]|laser:(808|jasper)|device:[A-Za-z0-9_.:-]+)$")

_lock = threading.RLock()


class HardwareBusyError(RuntimeError):
    """The requested change conflicts with a device another owner controls."""


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="milliseconds")


def _session():
    return database.SessionLocal()


# ---- resource names ----------------------------------------------------------

def dc(channel="*", device_id=None):
    if device_id is None:
        from core.power_supply import power_ctrl  # noqa: PLC0415
        device_id = power_ctrl.active
    return f"dc:{device_id}:{channel or '*'}"


def camera(cam_id):
    return f"camera:{cam_id}"


def _dc_parts(resource):
    """``dc:<device_id>:<channel>`` -> (device_id, channel); ids may contain ':'."""
    device_id, channel = resource[len("dc:"):].rsplit(":", 1)
    return device_id, channel


def for_device(device_id):
    """The lease resource of a registry device: a bound DC supply or another actuator."""
    try:
        from devices.bindings import get_binding_store  # noqa: PLC0415
        if get_binding_store().find_by_device_id(device_id):
            return dc("*", device_id=device_id)
    except Exception:  # noqa: BLE001 - fall back to the generic name
        pass
    return f"device:{device_id}"


def _check_resource(resource):
    if not RESOURCE_RE.match(str(resource)):
        raise ValueError(f"invalid lease resource: {resource!r}")
    return str(resource)


def _overlaps(a, b):
    """True when two resources name the same hardware (``*`` = whole supply)."""
    if a == b:
        return True
    if a.startswith("dc:") and b.startswith("dc:"):
        dev_a, ch_a = _dc_parts(a)
        dev_b, ch_b = _dc_parts(b)
        return dev_a == dev_b and "*" in (ch_a, ch_b)
    return False


def resources_from_declared(devices):
    """Map a protocol's declared ``devices`` onto lease resources.

    Accepts ``dc``/``power``/``dc:<channel>``/``dc:<device>:<channel>``,
    ``cam2``/``camera:cam2``, ``laser``/``laser:808`` and ``jasper``/``laser:jasper``.
    Anything else (instrument ids, sensors) is not a leased actuator.
    """
    found = []
    for raw in devices or []:
        text = str(raw or "").strip()
        lower = text.lower()
        if lower in ("dc", "power", "dc_power"):
            found.append(dc("*"))
        elif lower.startswith("dc:"):
            parts = text.split(":")
            found.append(dc(parts[1]) if len(parts) == 2 else text)
        elif re.fullmatch(r"cam[1-6]", lower):
            found.append(camera(lower))
        elif lower.startswith("camera:"):
            found.append(text)
        elif lower in ("laser", "laser:808", "808"):
            found.append("laser:808")
        elif lower in ("jasper", "laser:jasper"):
            found.append("laser:jasper")
    unique = []
    for resource in found:
        if RESOURCE_RE.match(resource) and resource not in unique:
            unique.append(resource)
    return unique


# ---- safe actions --------------------------------------------------------------

def _cut_dc(resource):
    from core.power_supply import power_ctrl  # noqa: PLC0415
    device_id, channel = _dc_parts(resource)
    channels = ["CH1", "CH2"] if channel == "*" else [channel]
    if power_ctrl.active == device_id:
        for name in channels:
            power_ctrl.cut_output(name)
        return
    from devices.dc_runtime import runtime_for_device  # noqa: PLC0415
    runtime = runtime_for_device(device_id, power_ctrl)
    for name in channels:
        runtime.cut_output(name)


def _laser_off(resource):
    if resource == "laser:808":
        from core.laser_controller import laser_ctrl  # noqa: PLC0415
        laser_ctrl.turn_off()
    elif resource == "laser:jasper":
        from core.jasper_controller import jasper_ctrl  # noqa: PLC0415
        jasper_ctrl.close_shutter()


def safe_action(resource):
    """Put one resource into its safe state. Never raises."""
    try:
        if resource.startswith("dc:"):
            _cut_dc(resource)
        elif resource.startswith("laser:"):
            _laser_off(resource)
        elif resource.startswith("device:"):
            from devices.service import get_registry  # noqa: PLC0415
            adapter = get_registry().get(resource[len("device:"):])
            if adapter is not None and hasattr(adapter, "stop"):
                adapter.stop()
        return True
    except Exception as exc:  # noqa: BLE001 - a safety action must not crash the caller
        print(f"[Leases] safe action for {resource} failed: {exc}")
        return False


# ---- queries --------------------------------------------------------------------

def _public(row, now=None):
    now = time.time() if now is None else now
    return {
        "resource": row.resource, "owner": row.owner, "kind": row.kind,
        "acquired_at": row.acquired_at, "heartbeat_at": row.heartbeat_at,
        "expires_at": row.expires_at, "ttl_sec": row.ttl_sec, "note": row.note,
        "expired": row.expires_epoch < now,
    }


def list_leases():
    with _session() as db:
        now = time.time()
        return [_public(row, now) for row in db.scalars(select(DeviceLeaseDB).order_by(DeviceLeaseDB.resource))]


def holder(resource):
    """The live lease that covers ``resource``, if any."""
    resource = _check_resource(resource)
    return next((lease for lease in list_leases()
                 if not lease["expired"] and _overlaps(lease["resource"], resource)), None)


def any_active(kinds=None):
    return [lease for lease in list_leases()
            if not lease["expired"] and (kinds is None or lease["kind"] in kinds)]


def _describe(lease):
    kind = lease["kind"]
    return (f"{lease['resource']} is controlled by {lease['owner']} ({kind}). "
            "Stop that run, or release the lease, and try again.")


# ---- lifecycle --------------------------------------------------------------------

def acquire(resources, owner, kind, ttl=DEFAULT_TTL_SEC, note=None):
    """Take every resource for ``owner`` or none of them.

    An expired lease in the way is handled first (safe action + removal).
    Returns the resources this call newly took; ones the owner already held
    are renewed but not returned, so a nested holder (a protocol's child run)
    releases only what it added.
    """
    wanted = []
    for resource in resources:
        resource = _check_resource(resource)
        if resource not in wanted:
            wanted.append(resource)
    owner = str(owner)
    with _lock:
        now = time.time()
        with _session() as db:
            rows = list(db.scalars(select(DeviceLeaseDB)))
            stale = [row.resource for row in rows
                     if row.owner != owner and row.expires_epoch < now
                     and any(_overlaps(row.resource, r) for r in wanted)]
            for row in rows:
                if row.owner == owner or row.resource in stale:
                    continue
                if any(_overlaps(row.resource, r) for r in wanted):
                    raise HardwareBusyError(_describe(_public(row, now)))
        for resource in stale:
            _expire(resource, reason="expired before a new owner acquired it")
        added = []
        with _session() as db:
            database.begin_write(db)
            stamp = _iso(now)
            for resource in wanted:
                row = db.get(DeviceLeaseDB, resource)
                if row is not None and row.owner == owner:
                    row.heartbeat_at = stamp
                    row.expires_epoch = now + row.ttl_sec
                    row.expires_at = _iso(row.expires_epoch)
                    continue
                if row is None:
                    row = DeviceLeaseDB(resource=resource, acquired_at=stamp)
                    db.add(row)
                added.append(resource)
                row.owner, row.kind, row.note = owner, str(kind), note
                row.heartbeat_at = stamp
                row.ttl_sec = float(ttl)
                row.expires_epoch = now + float(ttl)
                row.expires_at = _iso(now + float(ttl))
            db.commit()
    return added


def renew(owner):
    """Push every lease of ``owner`` forward by its TTL; returns how many."""
    with _lock, _session() as db:
        database.begin_write(db)
        now = time.time()
        rows = list(db.scalars(select(DeviceLeaseDB).where(DeviceLeaseDB.owner == str(owner))))
        for row in rows:
            row.heartbeat_at = _iso(now)
            row.expires_epoch = now + row.ttl_sec
            row.expires_at = _iso(row.expires_epoch)
        db.commit()
        return len(rows)


def release(owner, resources=None):
    """Drop ``owner``'s leases (all, or only ``resources``). No safe action."""
    with _lock, _session() as db:
        database.begin_write(db)
        query = select(DeviceLeaseDB).where(DeviceLeaseDB.owner == str(owner))
        rows = [row for row in db.scalars(query)
                if resources is None or row.resource in set(resources)]
        for row in rows:
            db.delete(row)
        db.commit()
        return [row.resource for row in rows]


def _expire(resource, reason):
    """Safe action, then remove the lease and tell the UI and the agent."""
    with _lock:
        with _session() as db:
            row = db.get(DeviceLeaseDB, resource)
            lease = _public(row) if row is not None else None
        if lease is None:
            return None
        ok = safe_action(resource)
        with _session() as db:
            database.begin_write(db)
            row = db.get(DeviceLeaseDB, resource)
            if row is not None:
                db.delete(row)
                db.commit()
    record = {**lease, "reason": reason, "safe_action_ok": ok}
    _announce("lease_expired", record)
    return record


def force_release(resource, actor="operator"):
    """Operator override: safe action and removal, whoever owns it."""
    resource = _check_resource(resource)
    record = _expire(resource, reason=f"released by {actor}")
    if record is None:
        raise KeyError(resource)
    return record


def expire_overdue(now=None):
    """Watchdog tick: handle every lease whose heartbeat stopped."""
    now = time.time() if now is None else now
    with _session() as db:
        overdue = [row.resource for row in db.scalars(
            select(DeviceLeaseDB).where(DeviceLeaseDB.expires_epoch < now))]
    return [record for resource in overdue
            if (record := _expire(resource, reason="heartbeat stopped")) is not None]


def recover_after_restart():
    """Every lease present at startup belongs to a process that is gone."""
    with _session() as db:
        leftovers = [row.resource for row in db.scalars(select(DeviceLeaseDB))]
    return [record for resource in leftovers
            if (record := _expire(resource, reason="backend restarted")) is not None]


def _announce(kind, record):
    try:
        from core.events import broadcast_event  # noqa: PLC0415
        broadcast_event("state_changed", {"domain": "leases"})
        broadcast_event("show_system_toast", {
            "type": "warning",
            "message": f"Lease on {record['resource']} ended ({record['reason']}); safe action "
                       + ("done." if record.get("safe_action_ok") else "FAILED - check the device."),
        })
    except Exception as exc:  # noqa: BLE001
        print(f"[Leases] could not broadcast {kind}: {exc}")
    try:
        from services import agent_events  # noqa: PLC0415
        agent_events.publish(kind, record)
    except Exception as exc:  # noqa: BLE001
        print(f"[Leases] could not publish {kind}: {exc}")


# ---- holding a lease ----------------------------------------------------------------

class Lease:
    """Leases held by one owner, kept alive by a heartbeat thread.

    The heartbeat renews while ``alive()`` is true (by default: until
    ``release``). ``watch(thread_or_process)`` ties it to a worker so a dead
    worker stops renewing and the watchdog takes over.
    """

    def __init__(self, resources, owner, kind, ttl=DEFAULT_TTL_SEC, note=None,
                 heartbeat_sec=HEARTBEAT_SEC):
        self.owner = str(owner)
        self.kind = kind
        self.resources = acquire(resources, self.owner, kind, ttl=ttl, note=note)
        self._alive = lambda: True
        self._stop = threading.Event()
        self._heartbeat_sec = heartbeat_sec
        self._thread = threading.Thread(target=self._beat, daemon=True,
                                        name=f"lease-heartbeat-{self.owner}")
        self._thread.start()

    def _beat(self):
        while not self._stop.wait(self._heartbeat_sec):
            try:
                if not self._alive():
                    return
                renew(self.owner)
            except Exception as exc:  # noqa: BLE001 - keep beating; the watchdog is the backstop
                print(f"[Leases] heartbeat for {self.owner} failed: {exc}")

    def watch(self, worker):
        if hasattr(worker, "is_alive"):
            self._alive = worker.is_alive
        elif hasattr(worker, "poll"):
            self._alive = lambda: worker.poll() is None
        else:
            self._alive = worker
        return self

    def release(self):
        self._stop.set()
        return release(self.owner, self.resources)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.release()
        return False


def transient(resources, kind="manual", note=None):
    """A lease held only for one manual change (``with transient([...]):``)."""
    return Lease(resources, f"{kind}:{uuid.uuid4().hex[:12]}", kind, note=note,
                 heartbeat_sec=HEARTBEAT_SEC)


# ---- watchdog thread ---------------------------------------------------------------

_watchdog_thread = None
_watchdog_stop = threading.Event()


def start_watchdog(interval=WATCHDOG_INTERVAL_SEC):
    global _watchdog_thread
    if _watchdog_thread is not None and _watchdog_thread.is_alive():
        return _watchdog_thread
    _watchdog_stop.clear()

    def run():
        while not _watchdog_stop.wait(interval):
            try:
                expire_overdue()
            except Exception as exc:  # noqa: BLE001
                print(f"[Leases] watchdog tick failed: {exc}")

    _watchdog_thread = threading.Thread(target=run, daemon=True, name="lease-watchdog")
    _watchdog_thread.start()
    return _watchdog_thread


def stop_watchdog():
    _watchdog_stop.set()
