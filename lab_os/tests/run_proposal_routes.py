"""Test-only proposal routes for the spec / steady-state executors.

The public ``POST /api/experiment-runs/spec`` and ``/steady-state`` routes
were removed: every top-level run is a protocol now, and these executors run
as protocol children. The executor tests still drive them over HTTP through
this router, which is mounted only in tests.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from automation.runs import service as runs
from schemas import ExperimentSpecStart

router = APIRouter(prefix="/api/experiment-runs", tags=["Experiment Runs (tests)"])


class ThermalProposal(ExperimentSpecStart):
    name: str = Field(min_length=1, max_length=200)
    reviewer_provider: str | None = None
    reviewer_model: str | None = None
    criterion: Literal["steps_completed", "steady_holds"]
    request_id: str = Field(min_length=1, max_length=120)
    max_attempts: int = Field(default=1, ge=1, le=20)
    max_total_sec: int = Field(gt=0, le=86400)


@router.post("/spec", status_code=201)
def propose_spec(proposal: ThermalProposal):
    try:
        return runs.propose_spec(proposal.model_dump(exclude_none=True))
    except runs.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class SteadyStateProposal(BaseModel):
    target_c: Literal[40]
    max_power_w: Literal[6]
    max_temp_c: Literal[60]
    cam_id: str = Field(default="cam2", pattern=r"^cam[1-6]$")
    profile_name: str | None = None
    request_id: str | None = Field(default=None, max_length=100)


@router.post("/steady-state", status_code=201)
def propose(proposal: SteadyStateProposal):
    try:
        return runs.propose_steady_state(
            proposal.cam_id, proposal.request_id, proposal.profile_name
        )
    except runs.RunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


