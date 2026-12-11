"""Instrument profiles, driver commissioning and agent scripts."""

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from instruments import drivers, hil, research
from instruments.profiles import InstrumentProfileStore, ProfileError
from services import script_runner


router = APIRouter(prefix="/api/instruments", tags=["Instruments"])

_store: InstrumentProfileStore | None = None


def get_store() -> InstrumentProfileStore:
    global _store
    if _store is None:
        _store = InstrumentProfileStore()
    return _store


def _refresh_devices():
    try:
        from devices.service import refresh_profile_adapters  # noqa: PLC0415
        refresh_profile_adapters()
    except Exception as exc:  # noqa: BLE001 - a device refresh must not fail the profile write
        print(f"[Instruments] Could not refresh profile devices: {exc}")


def _profile_binding(profile_id: str):
    try:
        from devices.bindings import get_binding_store  # noqa: PLC0415
        return get_binding_store().find_by_device_id(f"driver:{profile_id}")
    except Exception:  # noqa: BLE001
        return None


def _handle(exc):
    from services.leases import HardwareBusyError  # noqa: PLC0415

    if isinstance(exc, HardwareBusyError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (ProfileError, research.ResearchError, ValueError, TypeError)):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


class ProfileBody(BaseModel):
    profile: dict[str, Any]


class RevokeBody(BaseModel):
    revoked_by: str = Field(default="operator", max_length=120)
    note: str = Field(default="", max_length=500)


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=5, ge=1, le=8)


class FetchBody(BaseModel):
    url: str = Field(min_length=1, max_length=2000)


class DriverHilBody(BaseModel):
    confirm: bool = False
    allow_writes: bool = False
    allow_output_on: bool = False
    voltage: float | None = Field(default=None, ge=0, le=10000)
    current: float | None = Field(default=None, ge=0, le=10000)
    operator: str = Field(default="operator", max_length=120)
    note: str = Field(default="", max_length=500)


class ScriptBody(BaseModel):
    path: str = Field(min_length=1, max_length=300)
    args: list[str] = Field(default_factory=list, max_length=20)
    timeout_sec: int = Field(default=60, ge=1, le=300)
    confirm: bool = False
    operator: str = Field(default="agent", max_length=120)
    note: str = Field(default="", max_length=500)
    devices: list[str] = Field(default_factory=list, max_length=10)
    session_id: str = Field(default="", max_length=200)


@router.get("/profiles", summary="List instrument profiles")
def list_profiles(status: str | None = Query(default=None)):
    try:
        profiles = get_store().list_profiles(status=status)
        return {"profiles": profiles, "count": len(profiles)}
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/profiles", summary="Propose or update an instrument profile")
def upsert_profile(body: ProfileBody):
    """Profiles are proposed/unverified. Verification is a separate explicit action."""
    try:
        return get_store().upsert_profile(body.profile)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/profiles/{profile_id}", summary="Read one instrument profile")
def get_profile(profile_id: str):
    try:
        return get_store().require_profile(profile_id)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.delete("/profiles/{profile_id}", summary="Delete an unverified profile")
def delete_profile(profile_id: str):
    try:
        get_store().require_profile(profile_id)
        binding = _profile_binding(profile_id)
        if binding is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{binding.get('binding_id')} still binds this driver; "
                    "remove the DC device binding first"
                ),
            )
        deleted = get_store().delete_profile(profile_id)
        _refresh_devices()
        return {"deleted": deleted}
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/profiles/{profile_id}/hil/plan",
            summary="Describe the armed hardware-validation run")
def profile_hil_plan(profile_id: str):
    try:
        from instruments.drivers import prepare_driver  # noqa: PLC0415
        profile = get_store().require_profile(profile_id)
        return hil.hil_plan(prepare_driver(profile), profile)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/profiles/{profile_id}/hil",
             summary="Validate a profile driver against the real instrument")
def run_profile_hil(profile_id: str, body: DriverHilBody):
    """Run a short, armed hardware validation and store it on the profile."""
    try:
        return hil.attach_hil(
            get_store(), profile_id,
            confirmed=body.confirm,
            allow_writes=body.allow_writes,
            allow_output_on=body.allow_output_on,
            voltage=body.voltage,
            current=body.current,
            operator=body.operator,
            note=body.note,
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/profiles/{profile_id}/revoke-driver",
             summary="Withdraw driver approval")
def revoke_profile_driver(profile_id: str, body: RevokeBody):
    try:
        binding = _profile_binding(profile_id)
        if binding is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{binding.get('binding_id')} still binds this driver; "
                    "remove the DC device binding first"
                ),
            )
        revoked = drivers.revoke_driver(
            get_store(), profile_id,
            revoked_by=body.revoked_by, note=body.note,
        )
        _refresh_devices()
        return revoked
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/research/search", summary="Search the web for instrument documentation")
def search(body: SearchBody):
    try:
        return research.search_web(body.query, body.limit)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/research/fetch", summary="Fetch a public datasheet/manual as text")
def fetch(body: FetchBody):
    try:
        return research.fetch_document(body.url)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/scripts", summary="List agent scripts")
def list_scripts():
    return {"scripts": script_runner.list_scripts()}


@router.post("/scripts/run", summary="Run one agent script")
def run_script(body: ScriptBody):
    """Run a script under agent_workspace/scripts; writes stay in agent_workspace."""
    try:
        return script_runner.run_script(
            body.path, args=body.args, timeout_sec=body.timeout_sec,
            confirmed=body.confirm, operator=body.operator, note=body.note,
            devices=body.devices, session_id=body.session_id,
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)
