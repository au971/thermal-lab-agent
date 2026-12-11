"""Lab notebook API: search, add, read and delete lab notes."""

from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from services import lab_notes

router = APIRouter(prefix="/api/notes", tags=["Lab notes"])


class NoteBody(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    hypothesis: Optional[str] = None
    expected: Optional[str] = None
    observed: Optional[str] = None
    conclusion: Optional[str] = None
    failure_reason: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    tags: list[str] = Field(default_factory=list)
    run_id: Optional[str] = None
    campaign_id: Optional[str] = None
    session_id: Optional[str] = None
    data: Optional[dict[str, Any]] = None
    source: Literal["agent", "protocol", "user"] = "agent"


@router.get("", summary="Search lab notes (newest first)")
def search_notes(q: Optional[str] = None, tags: list[str] = Query(default=[]),
                 since: Optional[str] = None, until: Optional[str] = None,
                 run_id: Optional[str] = None, campaign_id: Optional[str] = None,
                 source: Optional[str] = None, limit: int = 20):
    """``q`` matches every word in any text field; every tag must match;
    ``since``/``until`` are ISO dates or date-times."""
    try:
        notes = lab_notes.search(q=q, tags=tags, since=since, until=until, run_id=run_id,
                                 campaign_id=campaign_id, source=source, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"notes": notes, "count": len(notes)}


@router.post("", summary="Add a lab note")
def add_note(body: NoteBody):
    fields = body.model_dump(exclude={"source"}, exclude_none=True)
    try:
        return lab_notes.add(source=body.source, **fields)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{note_id}", summary="Read one lab note")
def get_note(note_id: int):
    try:
        return lab_notes.get(note_id)
    except lab_notes.NoteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{note_id}", summary="Delete a lab note")
def delete_note(note_id: int):
    try:
        return lab_notes.delete(note_id)
    except lab_notes.NoteNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
