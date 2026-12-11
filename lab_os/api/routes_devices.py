"""Capability-based device discovery endpoints."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from devices.service import get_catalog, get_registry
from services import leases
from services.hardware_ownership import HardwareBusyError, hardware_change


class DeviceApplyBody(BaseModel):
    command: str = Field(min_length=1, max_length=80)
    value: float | int | None = None
    confirm: bool = False
    note: str = Field(default="", max_length=500)

router = APIRouter(prefix="/api/devices", tags=["Devices"])


@router.get("", summary="List devices and their capabilities")
def list_devices(include_state: bool = True):
    registry = get_registry()
    return {"devices": registry.describe_all(include_state=include_state)}


@router.get("/catalog", summary="Enumerate attached instruments read-only")
def device_catalog(probe: bool = False, visa: bool = True):
    """List serial/VISA transports, optionally sending the read-only *IDN? query.

    Probing is opt-in because opening a port can disturb a device another
    process is already using.  Unknown entries deliberately stay unknown.
    """
    return get_catalog().scan(probe=probe, include_visa=visa)


@router.get("/sila2/discover", summary="Discover SiLA 2 servers (read-only)")
def sila2_discover(timeout: float = 2.0):
    from devices.sila2 import Sila2DiscoveryError, discover_sila2
    try:
        return discover_sila2(timeout=timeout)
    except Sila2DiscoveryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# Lease resource of each non-DC actuator; DC supplies use dc:<device_id>:<channel>.
LASER_RESOURCES = {"laser808": "laser:808", "jasper": "laser:jasper"}


def _lease_resource(kind, device_id):
    if kind == "camera":
        return leases.camera(device_id)
    return LASER_RESOURCES.get(device_id) or f"device:{device_id}"


def _lease_view(lease):
    if not lease:
        return None
    owner = str(lease.get("owner") or "")
    return {**lease, "run_id": owner[len("run:"):] if owner.startswith("run:") else None}


@router.get("/overview", summary="Every device with its online state, enabled state and lease holder")
def device_overview():
    """One row per device for the operator's Devices view.

    DC supplies are enabled by binding them (``available`` lists the ones that
    can be bound) and one of them is the active supply; lasers, cameras and
    read-only instruments are listed for their state only. ``lease`` names the
    run or session that currently controls the device, if any.
    """
    from api.routes_power import list_bindings  # noqa: PLC0415 - shared DC view

    live = [lease for lease in leases.list_leases() if not lease.get("expired")]
    claimed = set()

    def holder(resource):
        lease = next((item for item in live if leases._overlaps(item["resource"], resource)), None)
        if lease:
            claimed.add(lease["resource"])
        return _lease_view(lease)

    dc = list_bindings()
    rows = []
    for device in dc.get("bindings") or []:
        resource = leases.dc("*", device_id=device["device_id"])
        probed = device.get("probed") is not False
        rows.append({
            "device_id": device["device_id"], "kind": "dc", "name": device.get("name") or device["device_id"],
            "connected": bool(device.get("connected")) if probed else None,
            "state_label": ("Connected" if device.get("connected") else "Disconnected") if probed else "Not probed",
            "is_on": bool(device.get("is_on")),
            "enabled": True, "active": bool(device.get("active")),
            "control_eligible": device.get("control_eligible"),
            "binding_id": device.get("binding_id"),
            "detail": " · ".join(
                f"{channel.get('label') or channel.get('id')}: {channel.get('max_voltage_v')} V / {channel.get('max_current_a')} A"
                for channel in device.get("channels") or []),
            "lease_resource": resource, "lease": holder(resource),
        })
    bound = {row["device_id"] for row in rows}
    for adapter in get_registry().all():
        if adapter.kind == "power_supply" or adapter.device_id in bound:
            continue  # the DC proxy and bound DC drivers are listed above
        try:
            health = adapter.health() or {}
        except Exception as exc:  # noqa: BLE001 - one broken adapter must not hide the rest
            health = {"connected": False, "error": str(exc)}
        connected = bool(health.get("connected"))
        if adapter.kind == "camera":
            label = "Streaming" if connected else "Stream off"
        else:
            label = "Connected" if connected else "Disconnected"
        resource = _lease_resource(adapter.kind, adapter.device_id)
        rows.append({
            "device_id": adapter.device_id, "kind": adapter.kind, "name": adapter.device_id,
            "connected": connected, "state_label": label,
            "is_on": health.get("is_on"), "enabled": None, "active": False,
            "detail": health.get("error") or "",
            "lease_resource": resource, "lease": holder(resource),
        })
    other = [_lease_view(lease) for lease in live if lease["resource"] not in claimed]
    return {"active_dc": dc.get("active"), "devices": rows,
            "available": dc.get("available") or [], "other_leases": other}


@router.get("/{device_id}", summary="Describe one device")
def get_device(device_id: str, include_state: bool = True):
    adapter = get_registry().get(device_id)
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"Unknown device: {device_id}")
    return adapter.describe(include_state=include_state)


def _actuation_adapter(device_id: str):
    adapter = get_registry().get(device_id)
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"Unknown device: {device_id}")
    constraints = adapter.constraints() if hasattr(adapter, "constraints") else {}
    if constraints.get("execution_allowed") is not True:
        raise HTTPException(
            status_code=403,
            detail=f"{device_id} has no approved actuation path",
        )
    return adapter


@router.post("/{device_id}/apply", summary="Apply one approved instrument command")
def apply_device_command(device_id: str, body: DeviceApplyBody):
    """Execute one declared command on an approved driver/OPC UA/SiLA adapter.

    The adapter owns value bounds, profile limits and the expected response;
    this route adds the human confirmation gate.
    """
    adapter = _actuation_adapter(device_id)
    if body.confirm is not True:
        raise HTTPException(status_code=400, detail="confirm=true is required for actuation")
    try:
        with hardware_change([leases.for_device(device_id)]):
            result = adapter.apply(body.command, value=body.value, confirm=True)
        return {
            "device_id": device_id,
            "command": body.command,
            "note": body.note,
            "result": result,
            "state": adapter.read_state(),
        }
    except HardwareBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/{device_id}/stop", summary="Best-effort safe stop for an actuator")
def stop_device(device_id: str):
    adapter = _actuation_adapter(device_id)
    return {"device_id": device_id, "stop": adapter.stop(), "state": adapter.read_state()}


@router.post("/{device_id}/probe", summary="Probe a read-only profile device")
def probe_device(device_id: str):
    """Explicitly run a verified profile's read-only commands.

    Device listing never opens a port; this endpoint is the opt-in probe and
    refuses devices that do not expose a safe read-only probe.
    """
    adapter = get_registry().get(device_id)
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"Unknown device: {device_id}")
    probe = getattr(adapter, "probe", None)
    if not callable(probe):
        raise HTTPException(status_code=400, detail=f"{device_id} has no read-only probe")
    return {"device_id": device_id, "health": adapter.health(), "probe": probe()}
