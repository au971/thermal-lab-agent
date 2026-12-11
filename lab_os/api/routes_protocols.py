"""Agent-authored protocol execution API."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from automation import operator_control, protocol_runs
from lab_sdk import validate_protocol

router = APIRouter(prefix="/api/protocols", tags=["Protocols"])


class ProtocolRequest(BaseModel):
    name: str = Field(default="Protocol", max_length=200)
    source: str = Field(default="")
    recipe: dict | None = None
    devices: list[str] = Field(default_factory=list)
    safety: dict = Field(default_factory=dict)
    plan_id: str | None = None
    session_id: str | None = None
    skill: str | None = None
    task_id: str | None = Field(default=None, max_length=120)
    # The user request that started the run; Activity names the group after it.
    task_title: str | None = Field(default=None, max_length=200)
    submission_id: str | None = Field(default=None, max_length=120)
    variables: dict = Field(default_factory=dict)
    max_duration_sec: int = Field(default=7200, ge=1, le=86400)
    auto_approve: bool = True
    notify_session: bool = True


class ProtocolCommand(BaseModel):
    action: str
    variables: dict = Field(default_factory=dict)


@router.post("/{run_id}/command")
def command_protocol(run_id: str, req: ProtocolCommand, request: Request):
    action = str(req.action or "").lower()
    try:
        operator_control.guard("run", run_id, request.headers.get("X-Lab-Client"), action)
    except operator_control.OperatorControlled as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if action == "pause":
        ok = protocol_runs.request_pause(run_id)
    elif action == "resume":
        ok = protocol_runs.request_resume(run_id)
    elif action == "continue":
        # Continue a multi-round loop paused on an anomaly.
        from automation import loop as loop_engine
        from services.loop_io import LabOsLoopIo
        ok = bool(loop_engine.resume(LabOsLoopIo(None), "continue"))
        protocol_runs.request_resume(run_id)
    elif action == "skip":
        ok = protocol_runs.request_skip(run_id)
    elif action == "stop":
        ok = protocol_runs.request_stop(run_id)
        if ok:
            from automation import controller
            controller.stop_control()
    elif action == "modify":
        ok = protocol_runs.request_modify(run_id, req.variables)
    else:
        raise HTTPException(status_code=422, detail="action must be pause, resume, continue, skip, stop or modify")
    if not ok:
        raise HTTPException(status_code=404, detail="Protocol run is not active")
    return {"status": "ok", "action": action}


@router.post("/run", status_code=202)
def run_protocol_endpoint(req: ProtocolRequest):
    source = req.source
    if not source and req.recipe:
        from automation.recipes import compile_recipe, preflight
        try:
            source = compile_recipe(req.recipe)
            preflight(req.recipe)  # refuse before a run record exists
        except ValueError as exc:
            raise HTTPException(status_code=422, detail={"errors": [str(exc)]}) from exc
    errors = validate_protocol(source)
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})

    run_id = protocol_runs.new_run_id()
    try:
        record = protocol_runs.start if req.auto_approve else protocol_runs.prepare
        state, existing = record(
            run_id, req.name, source, req.devices, req.safety, req.plan_id,
            session_id=req.session_id, variables=req.variables, skill=req.skill,
            max_duration_sec=req.max_duration_sec,
            notify_session=req.notify_session, task_id=req.task_id,
            task_title=req.task_title,
            submission_id=req.submission_id,
        )
        if req.skill and not existing:
            try:
                from automation import skills
                skills.record_skill_run(req.skill, run_id)
            except Exception:
                pass
    except protocol_runs.RunConflict as exc:
        protocol_runs.clear(run_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        protocol_runs.clear(run_id)
        raise

    if existing:
        # A retransmitted submission returns the run it already started.
        return {"status": state.get("status"), "run_id": state.get("run_id"),
                "idempotent": True}
    if not req.auto_approve:
        return {"status": "awaiting_approval", "run_id": run_id}
    protocol_runs.launch(run_id)
    return {"status": "started", "run_id": run_id}
