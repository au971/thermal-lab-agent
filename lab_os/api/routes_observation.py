"""Unified observation-plane health."""

from fastapi import APIRouter

from services import observation_service


router = APIRouter(prefix="/api/observation", tags=["Observation"])


@router.get("/health")
def health(cam_id: str = "cam2", run_id: str | None = None):
    return observation_service.get_health(cam_id=cam_id, run_id=run_id)
