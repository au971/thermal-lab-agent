"""Shared-secret auth token for /api/* endpoints."""

import json
import os
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse

_LAB_OS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTH_TOKEN_PATH = os.path.join(_LAB_OS_DIR, "auth-token.json")

def get_auth_token() -> str:

    try:
        with open(AUTH_TOKEN_PATH, "r", encoding="utf-8") as f:
            return json.load(f).get("token") or ""
    except Exception:
        pass
    token = secrets.token_hex(16)
    try:
        os.makedirs(os.path.dirname(AUTH_TOKEN_PATH), exist_ok=True)
        with open(AUTH_TOKEN_PATH, "w", encoding="utf-8") as f:
            json.dump({"token": token}, f)
    except Exception:
        pass
    return token

async def auth_middleware(request: Request, call_next):

    if request.method == "OPTIONS":
        return await call_next(request)
    path = request.url.path

    if not path.startswith("/api/") or path == "/api/ui/auth-token":
        return await call_next(request)
    provided = request.headers.get("X-Auth-Token") or request.query_params.get("token")
    if provided != get_auth_token():
        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    return await call_next(request)
