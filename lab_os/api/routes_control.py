"""Explicit stop for all active lab work."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from automation import stop as stop_service


router = APIRouter(prefix="/api/control", tags=["Control"])


class StopActiveRequest(BaseModel):
    campaign_id: str | None = Field(default=None, max_length=64)
    run_id: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=100)


@router.post("/stop-active")
def stop_active(body: StopActiveRequest | None = None):
    body = body or StopActiveRequest()
    return stop_service.stop_active(campaign_id=body.campaign_id, run_id=body.run_id)
