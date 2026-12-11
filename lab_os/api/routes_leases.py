"""Device leases: who controls which hardware, and the operator override."""

from fastapi import APIRouter, HTTPException, Request

from services import leases

router = APIRouter(prefix="/api/leases", tags=["Leases"])


@router.get("", summary="List device leases")
def list_leases():
    return {"leases": leases.list_leases()}


@router.post("/{resource}/release", summary="Force-release a lease (runs its safe action)")
def release_lease(resource: str, request: Request):
    actor = request.headers.get("X-Lab-Actor") or "operator"
    try:
        return leases.force_release(resource, actor=actor[:80])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"No lease on {resource}") from exc
