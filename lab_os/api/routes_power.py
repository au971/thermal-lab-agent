"""Power-supply control endpoints (SPD3303C / MP711057)."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from devices import dc_driver
from devices.bindings import BindingConflict, BindingError, get_binding_store
from schemas import PowerCommand, PowerDeviceSelect
from core.power_supply import power_ctrl
from devices.envelope import SafetyEnvelopeError
from services import leases
from services.hardware_ownership import HardwareBusyError, hardware_change

router = APIRouter(prefix="/api/power", tags=["Power Control"])


class DeviceBindingCreate(BaseModel):
    binding_id: str | None = Field(default=None, max_length=80)
    role: str = Field(default="dc", max_length=16)
    display_name: str = Field(min_length=1, max_length=120)
    runtime: dict[str, Any]
    channels: list[dict[str, Any]] = Field(min_length=1, max_length=16)
    nameplate: dict[str, Any] | None = None
    control_eligible: bool = False
    profile_id: str | None = Field(default=None, max_length=64)
    profile_hash: str | None = Field(default=None, max_length=100)
    source: str | None = Field(default=None, max_length=40)


def _actor(request: Request) -> str:
    return (request.headers.get("X-Lab-Client")
            or request.headers.get("X-Lab-Actor")
            or "api")[:40]


def _friendly_power_error(exc: Exception) -> str:
    """Keep OS-localized serial errors out of the UI."""
    text = str(exc)
    lowered = text.lower()
    if ("拒绝访问" in text or "access is denied" in lowered
            or "permissionerror" in lowered or "permission denied" in lowered):
        return ("The DC serial port is already in use by another process "
                "(access denied). Stop the other serial owner and retry.")
    if "could not open port" in lowered:
        return ("The DC serial port could not be opened. Check the cable and "
                "make sure no other program is using it.")
    if "did not match the approved pattern" in lowered:
        return ("The device did not return the approved acknowledgment for a "
                "write command. Omit expected_response for write-only SCPI "
                "commands, or verify the command syntax before actuation.")
    return text


def _raw_devices() -> dict[str, dict]:
    return {str(device.get("id")): device for device in power_ctrl.get_devices()}


def _enrich(binding: dict, raw: dict | None, active: str) -> dict:
    device = dict(raw or {})
    control_eligible = bool(binding.get("control_eligible"))
    if (binding.get("runtime") or {}).get("type") == "driver":
        # Older bindings were stored as manual-only; control eligibility now
        # follows the approved driver + HIL evidence reported by binding_status.
        control_eligible = bool((raw or {}).get("control_eligible", control_eligible))
    device.update({
        "id": binding["device_id"],
        "device_id": binding["device_id"],
        "binding_id": binding["binding_id"],
        "name": binding["display_name"],
        "template": binding.get("template", "dc_v1"),
        "channels": binding.get("channels") or [],
        "nameplate": binding.get("nameplate") or {},
        "control_eligible": control_eligible,
        "runtime": binding.get("runtime") or {},
        "profile_id": binding.get("profile_id"),
        "active": binding["device_id"] == active,
    })
    device.setdefault("connected", False)
    device.setdefault("is_on", False)
    device.setdefault("capabilities", {})
    return device


def _dc_state() -> dict:
    raw = _raw_devices()
    bindings = get_binding_store().list_bindings("dc")
    devices = []
    for binding in bindings:
        runtime = (binding.get("runtime") or {}).get("type")
        if runtime == "builtin":
            raw_device = raw.get(binding["device_id"])
        elif runtime == "driver":
            raw_device = dc_driver.binding_status(binding)
        else:
            raw_device = None
        devices.append(_enrich(binding, raw_device, power_ctrl.active))
    return {"active": power_ctrl.active, "devices": devices, "bindings": bindings}


def _is_power_kind(kind: str) -> bool:
    kind = str(kind or "").lower()
    return kind in {"power_supply", "dc_power_supply", "psu", "power"} \
        or "power_supply" in kind or kind.endswith("_psu")


def _available_candidates(bound_device_ids: set[str], bound_profiles: set[str]) -> list[dict]:
    try:
        from instruments.profiles import InstrumentProfileStore  # noqa: PLC0415
        profiles = InstrumentProfileStore().list_profiles()
    except Exception:  # noqa: BLE001 - a broken profile store must not hide built-ins
        profiles = []
    approved_driver_profiles = set()
    try:
        from instruments.drivers import driver_view  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        driver_view = lambda _profile: None  # noqa: E731
    bound_addresses = dc_driver.driver_transport_addresses()
    available_addresses: set[str] = set()
    driver_candidates = []
    for profile in profiles:
        if profile.get("status") != "verified" or not _is_power_kind(profile.get("kind")):
            continue
        driver = driver_view(profile)
        if driver is None or driver.get("status") != "approved":
            continue
        approved_driver_profiles.add(profile["profile_id"])
        if f"driver:{profile['profile_id']}" in bound_device_ids:
            continue
        candidate = dc_driver.driver_binding_candidate(profile, driver)
        address = str((driver.get("transport") or {})
                      .get("address_hint") or "").strip().upper()
        if candidate.get("ready") and address:
            if address in bound_addresses:
                candidate["ready"] = False
                candidate["reason"] = (
                    f"A driver binding already uses {address}; remove it before adding another."
                )
            elif address in available_addresses:
                candidate["ready"] = False
                candidate["reason"] = (
                    f"Another approved driver candidate already targets {address}; choose one."
                )
            else:
                available_addresses.add(address)
        driver_candidates.append(candidate)

    builtin_candidates = get_binding_store().available_builtins()
    mp = getattr(power_ctrl, "mp", None)
    mp_ports = set()
    if mp is not None:
        configured = str(getattr(mp, "port", "") or "").strip().upper()
        if configured:
            mp_ports.add(configured)
        try:
            mp_ports.update(str(port).upper() for port in mp.candidate_ports() if port)
        except Exception:  # noqa: BLE001
            pass
    for candidate in builtin_candidates:
        if candidate.get("candidate_id") == "builtin:mp711057":
            # Approved driver candidates are alternatives, not owners; only a
            # real bound driver blocks the built-in device.
            conflict_ports = mp_ports & bound_addresses
            if conflict_ports:
                candidate["ready"] = False
                candidate["reason"] = (
                    "An approved DC driver already targets "
                    + ", ".join(sorted(conflict_ports)) + "; remove it first."
                )

    candidates = [*builtin_candidates, *driver_candidates]
    for profile in profiles:
        if profile.get("status") != "verified":
            continue
        if not _is_power_kind(profile.get("kind")):
            continue
        if profile["profile_id"] in bound_profiles:
            continue
        if profile["profile_id"] in approved_driver_profiles:
            continue
        candidates.append({
            "candidate_id": f"profile:{profile['profile_id']}",
            "ready": False,
            "reason": "Verified profile only; approve a DC driver before it can control hardware.",
            "source": "verified_profile",
            "display_name": f"{profile.get('vendor', '')} {profile.get('model', '')}".strip(),
            "profile_id": profile["profile_id"],
            "kind": profile.get("kind"),
            "limits": profile.get("limits") or {},
            "sources": len(profile.get("sources") or []),
        })
    return candidates


@router.get("/devices", summary="List DC devices and the active selection")
def list_devices():
    state = _dc_state()
    return {"active": state["active"], "devices": state["devices"]}


@router.get("/bindings", summary="List DC bindings and addable candidates")
def list_bindings():
    state = _dc_state()
    bound_devices = {binding["device_id"] for binding in state["bindings"]}
    bound_profiles = {binding["profile_id"] for binding in state["bindings"]
                      if binding.get("profile_id")}
    return {
        "active": state["active"],
        "bindings": state["devices"],
        "available": _available_candidates(bound_devices, bound_profiles),
    }


@router.post("/bindings", status_code=201, summary="Bind a DC device")
def create_binding(body: DeviceBindingCreate, request: Request):
    payload = body.model_dump(exclude_none=True)
    try:
        runtime = payload.get("runtime") or {}
        if runtime.get("type") == "driver":
            validated = dc_driver.validate_driver_binding(payload)
            conflict = dc_driver.builtin_port_conflict(validated["driver"])
            if conflict:
                raise dc_driver.DriverBindingError(conflict)
            address = str((validated["driver"].get("transport") or {})
                          .get("address_hint") or "").strip().upper()
            if address and address in dc_driver.driver_transport_addresses():
                raise BindingConflict(
                    f"Another DC driver binding already uses {address}"
                )
        elif runtime.get("type") == "builtin" and runtime.get("adapter") == "mp711057":
            mp = getattr(power_ctrl, "mp", None)
            mp_ports = set()
            if mp is not None:
                configured = str(getattr(mp, "port", "") or "").strip().upper()
                if configured:
                    mp_ports.add(configured)
                try:
                    mp_ports.update(str(port).upper()
                                    for port in mp.candidate_ports() if port)
                except Exception:  # noqa: BLE001
                    pass
            if mp_ports & dc_driver.driver_transport_addresses():
                raise BindingConflict(
                    "An approved DC driver binding currently owns this port; "
                    "remove the driver binding first."
                )
        binding = get_binding_store().create_binding(
            payload, actor=_actor(request),
        )
        dc_driver.clear_device_cache()
        if binding["device_id"] == "mp711057":
            power_ctrl.restore_builtin("mp711057")
    except BindingConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (BindingError, dc_driver.DriverBindingError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    state = _dc_state()
    return {"binding": _enrich(binding, _raw_devices().get(binding["device_id"]),
                               power_ctrl.active),
            **state}


@router.delete("/bindings/{binding_id}", summary="Remove a DC device binding")
def delete_binding(binding_id: str, request: Request):
    store = get_binding_store()
    binding = store.get_binding(binding_id)
    if binding is None:
        raise HTTPException(status_code=404, detail=f"Unknown binding: {binding_id}")
    if binding["device_id"] == power_ctrl.active:
        raise HTTPException(
            status_code=409,
            detail="Select another DC device before removing this one",
        )
    runtime = (binding.get("runtime") or {}).get("type")
    if runtime == "driver":
        status = dc_driver.binding_status(binding)
        if status.get("probed"):
            try:
                device = dc_driver.device_for_binding(binding)
                _, _, is_on = device.read_hardware_params(device.channel_id)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=409,
                    detail="Cannot verify the driver output is off: "
                           + _friendly_power_error(exc),
                ) from exc
            if is_on:
                raise HTTPException(
                    status_code=409,
                    detail="Turn the device output off before removing it",
                )
        # An unprobed, non-active driver binding never opened the port in this
        # backend process, so it cannot have commanded the output here.
    else:
        raw = _raw_devices().get(binding["device_id"]) or {}
        if raw.get("is_on"):
            raise HTTPException(
                status_code=409,
                detail="Turn the device output off before removing it",
            )
    try:
        deleted = store.delete_binding(binding_id, actor=_actor(request))
        dc_driver.clear_device_cache()
        if binding["device_id"] == "mp711057":
            power_ctrl.release_builtin("mp711057")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown binding: {binding_id}") from exc
    state = _dc_state()
    return {"deleted": deleted, **state}


@router.post("/device", summary="Select the active DC device")
def select_device(cmd: PowerDeviceSelect):
    binding = get_binding_store().find_by_device_id(cmd.device_id)
    if binding is None:
        raise HTTPException(status_code=400, detail=f"DC device is not bound: {cmd.device_id}")
    if (binding.get("runtime") or {}).get("type") not in ("builtin", "driver"):
        raise HTTPException(status_code=422, detail="DC runtime is not enabled for this binding")
    try:
        with hardware_change([leases.dc("*", device_id=power_ctrl.active), leases.dc("*", device_id=cmd.device_id)]):
            power_ctrl.set_active(cmd.device_id)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    state = _dc_state()
    return {"active": state["active"], "devices": state["devices"]}


@router.get("/status/{channel}", summary="Read back a channel's params (GET)")
def get_status(channel: str):
    try:
        return power_ctrl.get_status(channel)
    except Exception as e:
        return {
            "device": power_ctrl.active,
            "channel": channel,
            "voltage": "0.00",
            "current": "0.00",
            "power": "0.00",
            "is_on": False,
            "is_connected": False,
            "error": _friendly_power_error(e),
        }


@router.post("/write", summary="Write params to a channel (POST)")
def write_power(cmd: PowerCommand):
    try:
        with hardware_change([leases.dc(str(cmd.channel), device_id=power_ctrl.active)]):
            return power_ctrl.write_channel_params(str(cmd.channel), cmd.voltage, cmd.current, cmd.is_on)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except SafetyEnvelopeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=_friendly_power_error(e))


@router.get("/info", summary="Device identification and error word")
def power_info():
    try:
        return power_ctrl.read_info()
    except Exception as e:
        raise HTTPException(status_code=500, detail=_friendly_power_error(e))
