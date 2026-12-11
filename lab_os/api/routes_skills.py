"""Reusable agent protocol skills."""

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from automation import skills

router = APIRouter(prefix="/api/skills", tags=["Skills"])


class SkillSave(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    source: str
    tags: list[str] = Field(default_factory=list)
    variables: dict = Field(default_factory=dict)


@router.get("")
def list_skills(q: Optional[str] = None):
    return {"skills": skills.list_skills(q)}


@router.get("/{slug}")
def get_skill(slug: str):
    try:
        return skills.get_skill(slug)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("")
def save_skill(req: SkillSave):
    try:
        return skills.save_skill(req.name, req.description, req.source,
                                 tags=req.tags, variables=req.variables)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/{slug}")
def delete_skill(slug: str):
    try:
        return skills.delete_skill(slug)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
