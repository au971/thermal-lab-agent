"""Closed-loop temperature control endpoints."""

from fastapi import APIRouter, HTTPException

from schemas import AgentDecisionSchema, ProfilePromoteSchema
from automation import controller as svc
from services import experiment_service

router = APIRouter(prefix="/api/temp-control", tags=["Temperature Control"])


@router.post("/stop", summary="Stop temperature control and cut output")
def stop():
    return svc.stop_control()


@router.get("/status", summary="Current temperature-control status")
def status():
    return svc.get_status()


@router.get("/supervision", summary="Windowed experiment-level supervision for the agent")
def supervision(window_sec: int = 20):
    return svc.get_supervision(window_sec)


@router.post("/finalize", summary="Finalize a run after its profile decision")
def finalize(run_id: str | None = None):
    try:
        return svc.finalize_temperature_run(run_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/decision", summary="Record an agent supervision/diagnosis decision")
def decision(cfg: AgentDecisionSchema):
    try:
        return svc.record_agent_decision(cfg.decision, cfg.reason, cfg.run_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/live-temperatures", summary="Current monitored camera readings for the dashboard")
def live_temperatures():
    # During recording use the monitor's observations for its cameras so the
    # stream header follows the same measurement as the experiment chart.
    return {"temperatures": {**svc.get_live_temperatures(), **experiment_service.get_live_temperatures()}}


@router.get("/profiles", summary="Active learned thermal profiles")
def profiles():
    return {"profiles": svc.get_profiles()}


@router.post("/profiles/promote", summary="Promote a run's profile candidate")
def promote_profile(cfg: ProfilePromoteSchema):
    try:
        return svc.promote_profile(
            cfg.run_id, cfg.action,
            target_profile=cfg.target_profile,
            new_name=cfg.new_name,
            reason=cfg.reason,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.delete("/profiles/{profile_name}", summary="Delete an active thermal profile")
def delete_profile(profile_name: str, reason: str | None = None):
    try:
        return svc.delete_profile(profile_name, reason=reason)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/history", summary="Cross-round run history (agent experience memory)")
def history():
    return {"runs": svc.get_history()}


@router.get("/result", summary="Summary of the last run")
def result():
    return svc.get_last_result()
