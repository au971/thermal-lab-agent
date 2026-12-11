"""Lab OS-owned email settings and sending.

The Python backend is the single owner of email configuration and delivery.
Clients (the web console and the agent tools) call this service through the
HTTP API. Configuration lives under the ``email`` key in ``config.local.json``
(machine-local, gitignored).
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import smtplib
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from config import get, set_configs

ROOT = Path(__file__).resolve().parents[1]
AGENT_EXPORTS = ROOT / "agent_workspace" / "exports"
COLLECTED_DATA = ROOT / "collected_data"

PROVIDERS = ("resend", "smtp", "webhook")
MAX_RECIPIENTS = 50
MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
TEST_COOLDOWN_SEC = 30
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_DEFAULTS: dict[str, Any] = {
    "provider": "resend",
    "defaultTo": "",
    "recipients": [],
    "selectedRecipients": [],
    "resend": {"apiKey": "", "from": ""},
    "smtp": {
        "host": "", "port": 465, "secure": True,
        "user": "", "pass": "", "from": "",
    },
    "webhook": {"url": "", "token": ""},
}

_last_test = {"at": 0.0}
_send_lock = threading.Lock()


class EmailConfigError(ValueError):
    pass


class EmailSendError(RuntimeError):
    pass


def _copy_defaults() -> dict:
    return json.loads(json.dumps(_DEFAULTS))


def _merge_defaults(raw: Any) -> dict:
    cfg = _copy_defaults()
    if not isinstance(raw, dict):
        return cfg
    for key in ("provider", "defaultTo"):
        if key in raw:
            cfg[key] = raw[key]
    for key in ("recipients", "selectedRecipients"):
        if isinstance(raw.get(key), list):
            cfg[key] = raw[key]
    for key in ("resend", "smtp", "webhook"):
        if isinstance(raw.get(key), dict):
            cfg[key].update(raw[key])
    return cfg


def _load() -> dict:
    raw = get("email")
    return _merge_defaults(raw if isinstance(raw, dict) else {})


def _validate_email(value: str, field: str) -> str:
    value = str(value or "").strip()
    if not EMAIL_RE.match(value):
        raise EmailConfigError(f"{field} must be a valid email address")
    return value


def _normalise_recipients(value: Any) -> list[dict]:
    if not isinstance(value, list):
        raise EmailConfigError("recipients must be an array")
    if len(value) > MAX_RECIPIENTS:
        raise EmailConfigError(f"at most {MAX_RECIPIENTS} recipients")
    recipients = []
    names = set()
    for index, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise EmailConfigError(f"recipients[{index}] must be an object")
        name = str(item.get("name") or "").strip()
        email = str(item.get("email") or "").strip()
        if not name or not email:
            raise EmailConfigError(f"recipients[{index}] needs both name and email")
        if name.lower() in names:
            raise EmailConfigError(f"duplicate recipient name: {name}")
        names.add(name.lower())
        recipients.append({"name": name, "email": _validate_email(email, f"recipients[{index}].email")})
    return recipients


def _merge_settings(current: dict, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise EmailConfigError("settings must be an object")
    cfg = _merge_defaults(current)

    if "provider" in payload:
        provider = str(payload["provider"] or "").strip().lower()
        if provider not in PROVIDERS:
            raise EmailConfigError(f"provider must be one of {', '.join(PROVIDERS)}")
        cfg["provider"] = provider

    if "defaultTo" in payload:
        value = str(payload["defaultTo"] or "").strip()
        cfg["defaultTo"] = _validate_email(value, "defaultTo") if value else ""

    if "recipients" in payload:
        cfg["recipients"] = _normalise_recipients(payload["recipients"])

    if "selectedRecipients" in payload:
        if not isinstance(payload["selectedRecipients"], list):
            raise EmailConfigError("selectedRecipients must be an array")
        selected = [str(item).strip() for item in payload["selectedRecipients"] if str(item).strip()]
        by_name = {item["name"] for item in cfg["recipients"]}
        unknown = [name for name in selected if name not in by_name]
        if unknown:
            raise EmailConfigError(f"selectedRecipients not found: {', '.join(unknown)}")
        cfg["selectedRecipients"] = selected

    resend = payload.get("resend")
    if isinstance(resend, dict):
        if "from" in resend:
            value = str(resend["from"] or "").strip()
            cfg["resend"]["from"] = _validate_email(value, "resend.from") if value else ""
        if resend.get("clearApiKey") is True:
            cfg["resend"]["apiKey"] = ""
        if resend.get("apiKey"):
            cfg["resend"]["apiKey"] = str(resend["apiKey"]).strip()

    smtp = payload.get("smtp")
    if isinstance(smtp, dict):
        for key in ("host", "user", "from"):
            if key in smtp:
                cfg["smtp"][key] = str(smtp[key] or "").strip()
        if "port" in smtp:
            try:
                port = int(smtp["port"])
            except (TypeError, ValueError) as exc:
                raise EmailConfigError("smtp.port must be an integer") from exc
            if not 1 <= port <= 65535:
                raise EmailConfigError("smtp.port must be between 1 and 65535")
            cfg["smtp"]["port"] = port
        if "secure" in smtp:
            cfg["smtp"]["secure"] = bool(smtp["secure"])
        if smtp.get("clearPass") is True:
            cfg["smtp"]["pass"] = ""
        if smtp.get("pass"):
            cfg["smtp"]["pass"] = str(smtp["pass"])
        if cfg["smtp"].get("from"):
            cfg["smtp"]["from"] = _validate_email(cfg["smtp"]["from"], "smtp.from")

    webhook = payload.get("webhook")
    if isinstance(webhook, dict):
        if "url" in webhook:
            cfg["webhook"]["url"] = str(webhook["url"] or "").strip()
        if webhook.get("clearToken") is True:
            cfg["webhook"]["token"] = ""
        if webhook.get("token"):
            cfg["webhook"]["token"] = str(webhook["token"])

    return cfg


def _validate_configured(cfg: dict) -> None:
    provider = cfg.get("provider")
    if provider == "resend":
        if not cfg["resend"].get("apiKey"):
            raise EmailConfigError("resend.apiKey is required")
        if not cfg["resend"].get("from"):
            raise EmailConfigError("resend.from is required")
        _validate_email(cfg["resend"]["from"], "resend.from")
    elif provider == "smtp":
        smtp = cfg["smtp"]
        if not smtp.get("host"):
            raise EmailConfigError("smtp.host is required")
        # Login is optional (an internal relay may accept mail without it),
        # but a user without a password, or the reverse, is a typo.
        if bool(smtp.get("user")) != bool(smtp.get("pass")):
            raise EmailConfigError("smtp.user and smtp.pass go together: set both, or neither for a relay without login")
        if not smtp.get("from"):
            raise EmailConfigError("smtp.from is required")
        _validate_email(smtp["from"], "smtp.from")
    elif provider == "webhook":
        url = cfg["webhook"].get("url")
        if not url.startswith(("http://", "https://")):
            raise EmailConfigError("webhook.url must start with http:// or https://")


def public_settings(cfg: dict | None = None) -> dict:
    cfg = cfg or _load()
    configured = True
    try:
        _validate_configured(cfg)
    except EmailConfigError:
        configured = False
    return {
        "provider": cfg["provider"],
        "defaultTo": cfg["defaultTo"],
        "recipients": cfg["recipients"],
        "selectedRecipients": cfg["selectedRecipients"],
        "resend": {
            "from": cfg["resend"].get("from", ""),
            "apiKeyConfigured": bool(cfg["resend"].get("apiKey")),
        },
        "smtp": {
            "host": cfg["smtp"].get("host", ""),
            "port": cfg["smtp"].get("port", 465),
            "secure": bool(cfg["smtp"].get("secure", True)),
            "user": cfg["smtp"].get("user", ""),
            "from": cfg["smtp"].get("from", ""),
            "passwordConfigured": bool(cfg["smtp"].get("pass")),
        },
        "webhook": {
            "url": cfg["webhook"].get("url", ""),
            "tokenConfigured": bool(cfg["webhook"].get("token")),
        },
        "configured": configured,
    }


def save_settings(payload: dict) -> dict:
    cfg = _merge_settings(_load(), payload)
    set_configs({"email": cfg})
    return public_settings(cfg)


def _recipient_map(cfg: dict) -> dict[str, str]:
    return {
        str(item.get("name") or "").strip(): str(item.get("email") or "").strip()
        for item in cfg.get("recipients") or []
        if item.get("name") and item.get("email")
    }


def resolve_recipients(cfg: dict, to: Any = None) -> list[str]:
    by_name = _recipient_map(cfg)
    if to:
        parts = re.split(r"[,，;；\s]+", str(to).strip())
        recipients = []
        for part in parts:
            if not part:
                continue
            if "@" in part:
                recipients.append(_validate_email(part, "to"))
            elif part in by_name:
                recipients.append(by_name[part])
            else:
                raise EmailConfigError(f"unknown recipient: {part}")
        if recipients:
            return recipients
    selected = [by_name[name] for name in cfg.get("selectedRecipients") or []
                if name in by_name]
    if selected:
        return selected
    if cfg.get("defaultTo"):
        return [cfg["defaultTo"]]
    raise EmailConfigError("no recipients selected and no defaultTo")


def _attachment_paths(paths: Any) -> list[Path]:
    if paths is None:
        return []
    if not isinstance(paths, list):
        raise EmailConfigError("attachments must be an array")
    if len(paths) > MAX_ATTACHMENTS:
        raise EmailConfigError(f"at most {MAX_ATTACHMENTS} attachments")
    allowed = (AGENT_EXPORTS.resolve(), COLLECTED_DATA.resolve())
    result = []
    total = 0
    for item in paths:
        path = Path(str(item))
        if not path.is_absolute():
            path = ROOT / path
        path = path.resolve()
        if not any(root == path or root in path.parents for root in allowed):
            raise EmailConfigError(
                "attachments must be under agent_workspace/exports/ or collected_data/"
            )
        if not path.is_file():
            raise EmailConfigError(f"attachment not found: {item}")
        total += path.stat().st_size
        if total > MAX_ATTACHMENT_BYTES:
            raise EmailConfigError("attachments exceed 20 MB")
        result.append(path)
    return result


# Resend's edge (Cloudflare) answers urllib's default User-Agent with
# 403 "error code: 1010", so every outbound request names itself.
USER_AGENT = "lab-os-email/1.0"
WEBHOOK_URL_LIMIT = 2000
# Built-in table only: the Windows registry maps .csv to Excel.
_MIME = mimetypes.MimeTypes()


def _send_resend(cfg: dict, to: list[str], subject: str, body: str,
                 attachments: list[Path]) -> dict:
    resend = cfg["resend"]
    payload: dict[str, Any] = {
        "from": resend["from"], "to": to, "subject": subject, "text": body,
    }
    if attachments:
        payload["attachments"] = [
            {"filename": path.name, "content": base64.b64encode(path.read_bytes()).decode("ascii")}
            for path in attachments
        ]
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {resend['apiKey']}", "Content-Type": "application/json",
                 "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            raw = reply.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise EmailSendError(f"resend HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise EmailSendError(f"resend unavailable: {exc.reason}") from exc
    return {"provider": "resend", "response": raw[:500]}


def _send_smtp(cfg: dict, to: list[str], subject: str, body: str,
               attachments: list[Path]) -> dict:
    smtp = cfg["smtp"]
    message = EmailMessage()
    message["From"] = smtp["from"]
    message["To"] = ", ".join(to)
    message["Subject"] = subject
    message.set_content(body)
    for path in attachments:
        kind, _ = _MIME.guess_type(path.name)
        maintype, subtype = (kind or "application/octet-stream").split("/", 1)
        message.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype,
                               filename=path.name)
    login = bool(smtp.get("user"))
    host, port = smtp["host"], int(smtp["port"])
    try:
        if smtp.get("secure", True):
            client = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30)
        else:
            client = smtplib.SMTP(host, port, timeout=30)
        with client:
            if not smtp.get("secure", True):
                client.ehlo()
                if client.has_extn("starttls"):
                    client.starttls(context=ssl.create_default_context())
                    client.ehlo()
                elif login:
                    # Never send a password in clear text.
                    raise EmailSendError(
                        f"smtp: {host}:{port} does not offer STARTTLS, so the password "
                        "would travel unencrypted; use SSL (port 465), a STARTTLS port "
                        "(usually 587), or a relay without login")
            if login:
                client.login(smtp["user"], smtp["pass"])
            client.send_message(message)
    except EmailSendError:
        raise
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailSendError(f"smtp login rejected for {smtp['user']}: check user/password "
                             f"(many providers need an app password) [{exc.smtp_code}]") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise EmailSendError(f"smtp server refused recipients: {', '.join(exc.recipients)}") from exc
    except smtplib.SMTPSenderRefused as exc:
        raise EmailSendError(f"smtp server refused sender {exc.sender} [{exc.smtp_code}]") from exc
    except ssl.SSLError as exc:
        raise EmailSendError(f"smtp TLS failed on {host}:{port} ({exc.reason}); "
                             "port 465 needs SSL on, 587 needs SSL off (STARTTLS)") from exc
    except (OSError, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected) as exc:
        raise EmailSendError(f"smtp cannot reach {host}:{port}: {exc}") from exc
    except smtplib.SMTPException as exc:
        raise EmailSendError(f"smtp send failed: {exc}") from exc
    return {"provider": "smtp", "login": login}


def _send_webhook(cfg: dict, to: list[str], subject: str, body: str,
                  attachments: list[Path]) -> dict:
    if attachments:
        raise EmailSendError("webhook delivery does not support attachments")
    webhook = cfg["webhook"]
    url = str(webhook["url"])
    token = str(webhook.get("token") or "")
    headers = {"User-Agent": USER_AGENT}
    if token:
        # Most services read a bearer header; the JSON body keeps it too.
        headers["Authorization"] = f"Bearer {token}"
    if "{title}" in url or "{body}" in url or "{token}" in url:
        # GET template (push services): the body is shortened so the URL stays
        # under WEBHOOK_URL_LIMIT characters.
        def fill(text: str) -> str:
            return (url.replace("{title}", urllib.parse.quote(subject))
                    .replace("{token}", urllib.parse.quote(token))
                    .replace("{body}", urllib.parse.quote(text)))
        text = body
        while len(fill(text)) > WEBHOOK_URL_LIMIT and text:
            over = len(fill(text)) - WEBHOOK_URL_LIMIT
            text = text[:max(0, len(text) - max(over // 3, 1) - 1)].rstrip() + "…"
            if text == "…":
                break
        target = fill(text)
        if len(target) > WEBHOOK_URL_LIMIT:
            raise EmailSendError(f"webhook URL is longer than {WEBHOOK_URL_LIMIT} characters even without the body; shorten the title")
        request = urllib.request.Request(target, headers=headers, method="GET")
    else:
        payload = {"title": subject, "body": body, "to": to}
        if token:
            payload["token"] = token
        request = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"}, method="POST",
        )
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            raw = reply.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise EmailSendError(f"webhook HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise EmailSendError(f"webhook unavailable: {exc.reason}") from exc
    return {"provider": "webhook", "response": raw[:500]}


def send_email(*, to: Any = None, subject: str, body: str,
               attachments: Any = None) -> dict:
    cfg = _load()
    _validate_configured(cfg)
    recipients = resolve_recipients(cfg, to)
    files = _attachment_paths(attachments)
    subject = str(subject or "").strip()
    body = str(body or "")
    if not subject:
        raise EmailConfigError("subject is required")
    if not body:
        raise EmailConfigError("body is required")
    provider = cfg["provider"]
    with _send_lock:
        if provider == "resend":
            result = _send_resend(cfg, recipients, subject, body, files)
        elif provider == "smtp":
            result = _send_smtp(cfg, recipients, subject, body, files)
        elif provider == "webhook":
            result = _send_webhook(cfg, recipients, subject, body, files)
        else:
            raise EmailConfigError(f"unknown provider: {provider}")
    return {"status": "sent", "to": recipients, **result}


def send_test_email(to: Any = None) -> dict:
    now = time.monotonic()
    if now - float(_last_test.get("at") or 0) < TEST_COOLDOWN_SEC:
        raise EmailConfigError("test email is rate-limited; wait before retrying")
    _last_test["at"] = now
    return send_email(
        to=to, subject="Lab OS email test",
        body="This is a test email from the Lab OS email configuration.",
    )
