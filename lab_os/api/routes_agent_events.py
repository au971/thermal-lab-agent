"""Agent event queue API: the agent service long-polls, acks and responds here."""

from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from services import agent_events

router = APIRouter(prefix="/api/agent-events", tags=["agent-events"])


class HeartbeatBody(BaseModel):
    consumer: str = Field(min_length=1, max_length=100)
    sessions: list[str] = Field(default_factory=list)


class AckBody(BaseModel):
    status: Literal["acked", "dropped"] = "acked"
    note: Optional[str] = None


class RespondBody(BaseModel):
    response: dict[str, Any]


class RouteBody(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)


class DismissBody(BaseModel):
    note: Optional[str] = Field(default=None, max_length=500)


def _translate(exc):
    if isinstance(exc, agent_events.AgentEventNotFound):
        return HTTPException(404, str(exc))
    if isinstance(exc, agent_events.AgentEventConflict):
        return HTTPException(409, str(exc))
    return HTTPException(400, str(exc))


@router.get("")
def list_agent_events(after: int = 0, wait: float = 0.0, status: Optional[str] = None,
                      session_id: Optional[str] = None, kind: Optional[str] = None,
                      limit: int = 50):
    """List events after a cursor; ``wait`` (≤30 s) long-polls for the next one.

    ``status=inbox`` lists events that found no chat session (UI fallback);
    ``status=pending`` is what the agent service consumes."""
    try:
        found = agent_events.wait_for_events(
            after=after, wait=wait, status=status, session_id=session_id,
            kind=kind, limit=limit)
    except ValueError as exc:
        raise _translate(exc)
    return {"events": found, "cursor": found[-1]["id"] if found else after}


@router.post("/heartbeat")
def post_heartbeat(body: HeartbeatBody):
    return agent_events.heartbeat(body.consumer, body.sessions)


@router.get("/{event_id}")
def get_agent_event(event_id: int):
    try:
        return agent_events.get_event(event_id)
    except Exception as exc:  # noqa: BLE001 - mapped to HTTP status
        raise _translate(exc)


@router.post("/{event_id}/ack")
def ack_agent_event(event_id: int, body: AckBody):
    try:
        return agent_events.ack(event_id, body.status, body.note)
    except Exception as exc:  # noqa: BLE001 - mapped to HTTP status
        raise _translate(exc)


@router.post("/{event_id}/respond")
def respond_agent_event(event_id: int, body: RespondBody):
    try:
        return agent_events.respond(event_id, body.response)
    except Exception as exc:  # noqa: BLE001 - mapped to HTTP status
        raise _translate(exc)


@router.post("/{event_id}/route")
def route_agent_event(event_id: int, body: RouteBody):
    """Hand an inbox event to a chat session; the agent picks it up from there."""
    try:
        return agent_events.route(event_id, body.session_id)
    except Exception as exc:  # noqa: BLE001 - mapped to HTTP status
        raise _translate(exc)


@router.post("/{event_id}/dismiss")
def dismiss_agent_event(event_id: int, body: DismissBody | None = None):
    """Close an inbox or pending event without delivering it."""
    try:
        return agent_events.dismiss(event_id, body.note if body else None)
    except Exception as exc:  # noqa: BLE001 - mapped to HTTP status
        raise _translate(exc)
