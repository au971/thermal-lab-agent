"""Agent activity timeline API (run events + agent events + lab notes)."""

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException

from services import activity

router = APIRouter(prefix="/api/activity", tags=["Activity"])


@router.get("", summary="Activity timeline of a campaign, a run, or the whole lab")
def get_activity(campaign_id: Optional[str] = None, run_id: Optional[str] = None,
                 task_id: Optional[str] = None, since: Optional[str] = None, limit: int = 300,
                 view: Literal["raw", "compact"] = "raw"):
    """Oldest first. A campaign includes every run under it; a run includes its
    child runs. Items come from run events (what was done), agent events (why
    the agent was woken and what came of it) and lab notes (the reasoning).
    ``task_id`` covers every run one user request started. ``view=compact``
    folds child-run duplicates and adds measurement milestones."""
    if sum(bool(value) for value in (campaign_id, run_id, task_id)) > 1:
        raise HTTPException(status_code=422, detail="give one of campaign_id, run_id or task_id")
    try:
        return activity.timeline(campaign_id=campaign_id, run_id=run_id, task_id=task_id,
                                 since=since, limit=limit, view=view)
    except activity.ActivityNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
