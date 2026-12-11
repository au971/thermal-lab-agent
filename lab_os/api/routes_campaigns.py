"""Campaign design and durable state for multi-run experiments."""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from automation import campaigns, design_service, operator_control


router = APIRouter(prefix="/api/campaigns", tags=["Campaigns"])


CampaignId = Annotated[str, Field(pattern=r"^campaign_[0-9]{8}_[0-9]{6}(?:_[0-9]+)?$")]


class CampaignCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    manifest: dict[str, Any]
    description: str | None = Field(default=None, max_length=2000)
    parent_campaign_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=120)


class CampaignUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    manifest: dict[str, Any] | None = None


class ApproveRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class DesignRequest(BaseModel):
    process_kind: str | None = None
    objective: dict[str, Any]
    constraints: list[dict[str, Any]] = Field(default_factory=list)
    template: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] | None = None
    variables: list[dict[str, Any]] | None = None
    limits: dict[str, Any] | None = None
    stopping: dict[str, Any] | None = None


class SubmitRequest(BaseModel):
    parameters: dict[str, Any]
    note: str | None = Field(default=None, max_length=500)


class ObservationRequest(BaseModel):
    metrics: dict[str, float]
    valid: bool = True
    run_id: str | None = None
    failure_class: str | None = Field(default=None, max_length=120)


def _actor(request: Request) -> str:
    return (request.headers.get("X-Lab-Client")
            or request.headers.get("X-Lab-Actor")
            or "api")[:40]


def _client(request: Request) -> str:
    return str(request.headers.get("X-Lab-Client") or "")


def _guard(campaign_id, request: Request):
    """Agent/MCP may not steer a campaign the operator has taken over."""
    operator_control.guard("campaign", str(campaign_id), _client(request))


def _handle(exc):
    if isinstance(exc, operator_control.OperatorControlled):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, operator_control.NotFound):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, campaigns.CampaignNotFound):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, campaigns.CampaignConflict):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, (ValueError, TypeError)):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


@router.post("", status_code=201)
def create(body: CampaignCreate, request: Request):
    try:
        return campaigns.create_campaign(
            body.name, body.manifest,
            description=body.description, parent_campaign_id=body.parent_campaign_id,
            actor=_actor(request), session_id=body.session_id,
        )
    except Exception as exc:  # noqa: BLE001 - translated to HTTP below
        _handle(exc)


@router.get("")
def list_campaigns(status: str | None = None, limit: int = 50):
    try:
        return {"campaigns": campaigns.list_campaigns(status, limit)}
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/processes", summary="List process templates the queue can run")
def list_processes():
    from automation import processes
    return {"processes": [process.describe() for process in processes.all_processes()]}


@router.post("/design", summary="Derive a campaign design from objective and constraints")
def design(body: DesignRequest):
    """Return a draft manifest; it is not created until POST /api/campaigns."""
    try:
        return design_service.design_campaign(body.model_dump(exclude_none=True)).as_dict()
    except Exception as exc:  # noqa: BLE001 - translated to HTTP
        _handle(exc)


@router.get("/{campaign_id}")
def get(campaign_id: CampaignId):
    try:
        return campaigns.get_campaign(str(campaign_id))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/{campaign_id}/events", summary="Full event history of a campaign (cursor paging)")
def events(campaign_id: CampaignId, after: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=500)):
    try:
        return campaigns.campaign_events(str(campaign_id), after=after, limit=limit)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.patch("/{campaign_id}")
def update(campaign_id: CampaignId, body: CampaignUpdate):
    try:
        return campaigns.update_campaign(
            str(campaign_id), name=body.name, description=body.description, manifest=body.manifest,
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/approve")
def approve(campaign_id: CampaignId, request: Request, body: ApproveRequest | None = None):
    try:
        note = body.note if body else None
        return campaigns.approve_campaign(str(campaign_id), actor=_actor(request), note=note)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/start")
def start(campaign_id: CampaignId, request: Request):
    try:
        _guard(campaign_id, request)
        return campaigns.start_campaign(str(campaign_id), actor=_actor(request))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/pause")
def pause(campaign_id: CampaignId, request: Request):
    try:
        return campaigns.pause_campaign(str(campaign_id), actor=_actor(request))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/resume")
def resume(campaign_id: CampaignId, request: Request):
    try:
        _guard(campaign_id, request)
        return campaigns.resume_campaign(str(campaign_id), actor=_actor(request))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/takeover", summary="Operator takes over: pause and keep the agent out")
def takeover(campaign_id: CampaignId, request: Request):
    try:
        return operator_control.take_over("campaign", str(campaign_id), actor=_actor(request))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/handback", summary="Hand a taken-over campaign back and resume it")
def handback(campaign_id: CampaignId, request: Request):
    try:
        return operator_control.hand_back("campaign", str(campaign_id), actor=_actor(request))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/stop")
def stop(campaign_id: CampaignId, request: Request):
    try:
        return campaigns.stop_campaign(str(campaign_id), actor=_actor(request))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/candidates", status_code=201)
def submit_candidate(campaign_id: CampaignId, body: SubmitRequest, request: Request):
    try:
        _guard(campaign_id, request)
        return campaigns.submit_candidate(
            str(campaign_id), body.parameters, note=body.note or "",
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/{campaign_id}/candidates/{candidate_id}/observe")
def observe(campaign_id: CampaignId, candidate_id: str, body: ObservationRequest):
    try:
        return campaigns.observe_candidate(
            str(campaign_id), candidate_id, body.metrics,
            valid=body.valid, run_id=body.run_id, failure_class=body.failure_class,
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/{campaign_id}/report")
def report(campaign_id: CampaignId):
    try:
        return campaigns.campaign_report(str(campaign_id))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.get("/{campaign_id}/bundle")
def bundle(campaign_id: CampaignId):
    try:
        data = campaigns.campaign_bundle(str(campaign_id))
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{campaign_id}-bundle.zip"'},
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.delete("/{campaign_id}")
def delete(campaign_id: CampaignId):
    try:
        return campaigns.delete_campaign(str(campaign_id))
    except Exception as exc:  # noqa: BLE001
        _handle(exc)
