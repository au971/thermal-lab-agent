import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.auth as auth

@pytest.fixture
def auth_client(monkeypatch, tmp_path):

    token_file = tmp_path / "auth-token.json"
    monkeypatch.setattr(auth, "AUTH_TOKEN_PATH", str(token_file))

    app = FastAPI()
    app.middleware("http")(auth.auth_middleware)

    @app.get("/api/test")
    def test_endpoint():
        return {"ok": True}

    @app.get("/api/ui/auth-token")
    def read_token():
        return {"token": auth.get_auth_token()}

    return TestClient(app)

def test_no_token_returns_401(auth_client):
    assert auth_client.get("/api/test").status_code == 401

def test_correct_token_returns_200(auth_client):
    token = auth.get_auth_token()
    resp = auth_client.get("/api/test", headers={"X-Auth-Token": token})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}

def test_wrong_token_returns_401(auth_client):
    auth.get_auth_token()
    resp = auth_client.get("/api/test", headers={"X-Auth-Token": "wrong"})
    assert resp.status_code == 401

def test_token_via_query_param(auth_client):
    token = auth.get_auth_token()
    assert auth_client.get(f"/api/test?token={token}").status_code == 200

def test_bootstrap_route_is_exempt(auth_client):
    resp = auth_client.get("/api/ui/auth-token")
    assert resp.status_code == 200
    assert "token" in resp.json()

def test_non_api_path_is_exempt(auth_client):

    assert auth_client.get("/health").status_code == 404
