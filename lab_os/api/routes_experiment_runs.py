"""Persistent experiment proposal, approval, monitoring and raw data."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field

from automation import operator_control
from automation.runs import service as runs


router = APIRouter(prefix="/api/experiment-runs", tags=["Experiment Runs"])


BatchId = Annotated[str, Field(pattern=r"^(?:[0-9]{8}_[0-9]{6}(?:_[0-9]+)?|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|loop_[0-9]{8}_[0-9]{6}|protocol_[0-9]{8}_[0-9]{6}(?:_[0-9]+)?)$")]


@router.get("")
def list_project_runs(plan_id: str | None = None, limit: int | None = None,
                      kind: str | None = None, status: str | None = None,
                      q: str | None = None):
    return runs.project_runs(plan_id, limit=limit, kind=kind, status=status,
                             query=q)


@router.get("/latest")
def latest():
    return runs.get_latest_run()


@router.get("/{run_id}")
def status(run_id: BatchId):
    try:
        return runs.get_run(str(run_id))
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{run_id}/events", summary="Full event history of a run (cursor paging)")
def run_events(run_id: BatchId, after: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=500)):
    try:
        return runs.run_event_page(str(run_id), after=after, limit=limit)
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/science")
def annotate_science(run_id: BatchId, science: dict):
    try:
        return runs.annotate_science(str(run_id), science)
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{run_id}/approve", status_code=202)
def approve(run_id: BatchId):
    try:
        return runs.approve(str(run_id))
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/withdraw")
def withdraw(run_id: BatchId):
    try:
        return runs.cancel(run_id, pending_only=True)
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/takeover", summary="Operator takes over: pause the run and keep the agent out")
def takeover(run_id: BatchId, request: Request):
    actor = (request.headers.get("X-Lab-Actor") or request.headers.get("X-Lab-Client") or "operator")[:40]
    try:
        return operator_control.take_over("run", str(run_id), actor=actor)
    except operator_control.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/handback", summary="Hand a taken-over run back and resume it")
def handback(run_id: BatchId, request: Request):
    actor = (request.headers.get("X-Lab-Actor") or request.headers.get("X-Lab-Client") or "operator")[:40]
    try:
        return operator_control.hand_back("run", str(run_id), actor=actor)
    except operator_control.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/cancel")
def cancel(run_id: BatchId):
    try:
        return runs.cancel(str(run_id))
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/retry", status_code=202)
def retry(run_id: BatchId):
    try:
        return runs.retry(str(run_id))
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except runs.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/{run_id}")
def delete(run_id: BatchId):
    try:
        return runs.delete(str(run_id))
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except runs.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{run_id}/samples.csv")
def samples(run_id: BatchId, batch_id: BatchId | None = None):
    try:
        path = runs.get_samples_path(run_id, batch_id)
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path, media_type="text/csv", filename=f"{batch_id or run_id}-samples.csv")


@router.get("/{run_id}/measurements")
def measurements(run_id: BatchId, batch_id: BatchId | None = None):
    try:
        return runs.measurements(run_id, batch_id)
    except runs.RunNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
