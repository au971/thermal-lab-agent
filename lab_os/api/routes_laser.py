"""Laser endpoints: 808 nm module control + Jasper X0 monitoring/shutter/power."""

from fastapi import APIRouter, HTTPException

from core.jasper_controller import jasper_ctrl
from core.laser_controller import laser_ctrl
from schemas import LaserPowerRequest
from services.hardware_ownership import HardwareBusyError, hardware_change

router = APIRouter(prefix="/api/laser", tags=["Laser"])
lasers_router = APIRouter(prefix="/api/lasers", tags=["Lasers"])


@router.post("/toggle")
def toggle_laser(state: bool):
    try:
        with hardware_change(["laser:808"]):
            success = laser_ctrl.turn_off() if not state else laser_ctrl.turn_on()
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if not success:
        raise HTTPException(status_code=500, detail="Laser not connected")
    return {"status": "success", "is_on": laser_ctrl.is_on}


@router.get("/status")
def get_laser_status():
    is_connected = laser_ctrl.ser is not None and laser_ctrl.ser.is_open
    return {
        "is_on": laser_ctrl.is_on,
        "is_connected": is_connected,
    }


def _module_status():
    connected = laser_ctrl.ser is not None and laser_ctrl.ser.is_open
    return {
        "id": "module",
        "label": "808 nm",
        "driver": "cp2102",
        "connected": connected,
        "is_on": bool(laser_ctrl.is_on),
        "emission_enabled": bool(laser_ctrl.is_on),
        "shutter": None,
        "state": "ON" if laser_ctrl.is_on else ("OFF" if connected else "DISCONNECTED"),
        "errors": [],
    }


@lasers_router.get("")
def list_lasers():
    return {
        "module": _module_status(),
        "jasper": jasper_ctrl.get_status(),
    }


@lasers_router.get("/jasper/status")
def get_jasper_status():
    return jasper_ctrl.get_status()


@lasers_router.post("/jasper/shutter")
def set_jasper_shutter(state: str, confirm: bool = False):
    state_l = (state or "").strip().lower()
    if state_l not in ("open", "close"):
        raise HTTPException(status_code=400, detail="state must be 'open' or 'close'")
    if state_l == "open" and not confirm:
        raise HTTPException(
            status_code=400,
            detail="Opening the Jasper shutter requires confirm=true",
        )
    try:
        with hardware_change(["laser:jasper"]):
            return jasper_ctrl.set_shutter(state_l == "open", confirm=confirm)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))


@lasers_router.post("/jasper/power")
def set_jasper_power(req: LaserPowerRequest):
    try:
        with hardware_change(["laser:jasper"]):
            return jasper_ctrl.set_power(req.power_w)
    except HardwareBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))


@lasers_router.post("/emergency_stop")
def emergency_stop():
    result = {}
    try:
        ok = laser_ctrl.turn_off()
        result["module"] = {"ok": ok, "is_on": laser_ctrl.is_on}
    except Exception as e:
        result["module"] = {"ok": False, "error": str(e)}
    try:
        result["jasper"] = jasper_ctrl.close_shutter()
    except Exception as e:
        result["jasper"] = {"ok": False, "error": str(e)}
    return {"status": "success", "devices": result}
