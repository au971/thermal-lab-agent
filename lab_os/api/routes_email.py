"""Lab OS-owned email settings and delivery.

Clients call these routes; no client reads a config file directly.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field

from services import email_service

router = APIRouter(prefix="/api/email", tags=["Email"])


class TestEmailBody(BaseModel):
    to: str | None = Field(default=None, max_length=500)


class SendEmailBody(BaseModel):
    to: str | None = Field(default=None, max_length=500)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=100_000)
    attachments: list[str] | None = Field(default=None, max_length=20)


def _handle(exc: Exception):
    if isinstance(exc, email_service.EmailConfigError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, email_service.EmailSendError):
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    raise exc


@router.get("/settings", summary="Read sanitized email settings (secrets masked)")
def get_settings():
    try:
        return email_service.public_settings()
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.put("/settings", summary="Update email settings and recipients atomically")
def update_settings(payload: dict[str, Any] = Body(...)):
    try:
        return email_service.save_settings(payload)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/test", summary="Send a rate-limited test email from the saved settings")
def test_settings(body: TestEmailBody | None = None):
    try:
        return email_service.send_test_email(to=body.to if body else None)
    except Exception as exc:  # noqa: BLE001
        _handle(exc)


@router.post("/send", summary="Send email through the configured provider")
def send(body: SendEmailBody):
    try:
        return email_service.send_email(
            to=body.to,
            subject=body.subject,
            body=body.body,
            attachments=body.attachments,
        )
    except Exception as exc:  # noqa: BLE001
        _handle(exc)
