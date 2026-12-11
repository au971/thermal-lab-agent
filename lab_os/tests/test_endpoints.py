"""Service URLs have one source: shared/endpoints.json (+ local/env overrides)."""

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

import config

LAB_OS = Path(__file__).resolve().parents[1]
REPO = LAB_OS.parent
SHARED = json.loads((REPO / "shared" / "endpoints.json").read_text(encoding="utf-8"))


def _clear_env(monkeypatch):
    for name in ("LAB_BACKEND_URL", "LAB_AGENT_URL", "LAB_FRONTEND_URL",
                 "LAB_OS_HOST", "LAB_OS_CORS_ORIGINS"):
        monkeypatch.delenv(name, raising=False)


def test_defaults_come_from_the_shared_file(monkeypatch):
    _clear_env(monkeypatch)
    for key in ("backend_url", "agent_url", "frontend_url"):
        monkeypatch.setitem(config.CONFIG, key, SHARED[key])
    assert config.endpoints() == {key: SHARED[key].rstrip("/") for key in SHARED}
    assert config._endpoint_defaults() == {key: SHARED[key].rstrip("/") for key in SHARED}


def test_local_config_and_env_override_in_that_order(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setitem(config.CONFIG, "backend_url", "http://10.0.0.2:9100/")
    assert config.backend_url() == "http://10.0.0.2:9100"
    monkeypatch.setenv("LAB_BACKEND_URL", "http://127.0.0.1:9200")
    assert config.backend_url() == "http://127.0.0.1:9200"
    monkeypatch.setenv("LAB_AGENT_URL", "http://127.0.0.1:9300")
    assert config.agent_url() == "http://127.0.0.1:9300"


def test_backend_bind_follows_the_url_and_defaults_to_loopback(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setitem(config.CONFIG, "backend_url", SHARED["backend_url"])
    host, port = config.backend_bind()
    assert host == "127.0.0.1"
    assert port == int(SHARED["backend_url"].rsplit(":", 1)[1])
    monkeypatch.setenv("LAB_BACKEND_URL", "http://127.0.0.1:9100")
    assert config.backend_bind() == ("127.0.0.1", 9100)
    monkeypatch.setenv("LAB_OS_HOST", "0.0.0.0")
    assert config.backend_bind() == ("0.0.0.0", 9100)


def test_cors_origins_cover_frontend_and_backend_aliases(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setitem(config.CONFIG, "frontend_url", "http://localhost:5173")
    monkeypatch.setitem(config.CONFIG, "backend_url", "http://127.0.0.1:8000")
    assert set(config.cors_origins()) == {
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:8000", "http://127.0.0.1:8000",
    }
    monkeypatch.setenv("LAB_OS_CORS_ORIGINS", "*")
    assert config.cors_origins() == ["*"]


def test_endpoint_api_returns_the_resolved_urls(monkeypatch):
    _clear_env(monkeypatch)
    import main

    # Never run the app lifespan here: it opens the real database and hardware.
    def forbidden(*_args, **_kwargs):
        raise AssertionError("the app lifespan must not run in this test")

    for name in ("init_db", "init_power_supply", "get_video_manager", "start_campaign_scheduler"):
        monkeypatch.setattr(main, name, forbidden)
    token = main.get_auth_token()
    client = TestClient(main.app)  # no context manager -> no lifespan
    assert client.get("/api/config/endpoints").status_code == 401
    reply = client.get("/api/config/endpoints", headers={"X-Auth-Token": token})
    assert reply.status_code == 200
    assert reply.json() == config.endpoints()


_PORT = re.compile(r"(127\.0\.0\.1|localhost|\[::1\]):(8000|3000|5173)\b")
_SOURCES = [
    ("*.py", ["lab_os/api", "lab_os/automation", "lab_os/core", "lab_os/services",
              "lab_os/devices", "lab_os/instruments", "lab_os/tools", "lab_os/lab_sdk"]),
    ("*.ts", ["lab_agent/.pi/extensions", "lab_frontend/src"]),
    ("*.vue", ["lab_frontend/src"]),
    ("*.js", ["lab_frontend/src", "lab_agent/agent_runtime"]),
]
_FILES = ["lab_os/main.py", "lab_os/config.py", "lab_os/power_watchdog.py", "lab_agent/server.js",
          "lab_frontend/vite.config.ts"]


def test_no_service_port_is_hardcoded_outside_the_endpoint_source():
    paths = [REPO / name for name in _FILES]
    for pattern, roots in _SOURCES:
        for root in roots:
            paths.extend((REPO / root).rglob(pattern))
    offenders = []
    for path in paths:
        parts = set(path.parts)
        if parts & {"node_modules", "__pycache__", "dist"} or ".test." in path.name:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _PORT.search(line) and "placeholder" not in line:
                offenders.append(f"{path.relative_to(REPO)}:{number}: {line.strip()}")
    assert offenders == []
