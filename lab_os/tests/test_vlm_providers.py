import json
from contextlib import nullcontext
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from api import routes_experiment, routes_vlm
from services import vlm_providers


def test_vlm_provider_migration_selection_and_credentials(tmp_path, monkeypatch):
    legacy = {"provider": "1", "model_id": "same", "base_url": "https://first.example/v1",
              "api": "openai", "api_key": "first-key"}
    local = tmp_path / "config.local.json"
    local.write_text(json.dumps({"camera_names": ["test"], **{"vlm_" + k: v for k, v in legacy.items()}}))
    monkeypatch.setattr(config, "_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG", config._load())
    runtime = dict(legacy)
    monkeypatch.setattr(routes_experiment.vlm_service, "vlm_node_config", runtime)
    monkeypatch.setattr(routes_experiment, "hardware_change", nullcontext)
    app = FastAPI()
    app.include_router(routes_experiment.router)
    client = TestClient(app)
    settings = "/api/experiment/settings/vlm"
    models = "/api/experiment/vlm/models"
    rows = client.get(settings).json()["providers"]
    assert len(rows) == 1 and rows[0]["has_api_key"]
    rows.append({"id": "second", "base_url": "https://second.example", "api": "anthropic", "api_key": "second-key"})
    assert client.post(settings, json={"providers": rows}).is_success
    assert runtime == legacy
    public = client.get(settings)
    assert "first-key" not in public.text and "second-key" not in public.text
    request = Mock(return_value=Mock(status_code=200, json=lambda: {"data": [{"id": "same"}]}))
    monkeypatch.setattr(vlm_providers.requests, "get", request)
    for provider in ["1", "second"]:
        assert client.get(models, params={"provider": provider}).json()["models"][0]["id"] == "same"
    first, second = request.call_args_list
    assert first.kwargs["headers"] == {"Authorization": "Bearer first-key"}
    assert second.args[0] == "https://second.example/v1/models"
    assert second.kwargs["headers"]["x-api-key"] == "second-key"
    assert client.post(settings, json={"provider": "second", "model_id": "same"}).is_success
    assert runtime["api_key"] == "second-key" and runtime["base_url"] == "https://second.example"
    assert config._load()["vlm_provider"] == "second" and config._load()["camera_names"] == ["test"]
    rows = client.get(settings).json()["providers"]
    rows[1]["base_url"] = "https://replacement.example"
    assert client.post(settings, json={"providers": rows}).is_success
    assert runtime["api_key"] == ""
    assert client.post(settings, json={"provider": "1", "model_id": "same"}).is_success
    assert runtime == legacy


def test_delete_active_fallback_empty_reload_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(routes_experiment.power_ctrl, "control_eligible", lambda: True)
    monkeypatch.setattr(config, "_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG", config._load())
    runtime = {k: config.get("vlm_" + k) for k in ("provider", "model_id", "api", "api_key", "base_url")}
    monkeypatch.setattr(routes_experiment.vlm_service, "vlm_node_config", runtime)
    state = routes_experiment.experiment_service.get_run_state()
    monkeypatch.setattr(state, "is_running", False)
    app = FastAPI()
    app.include_router(routes_experiment.router)
    app.include_router(routes_vlm.router)
    client = TestClient(app)
    settings = "/api/experiment/settings/vlm"
    rows = [{"id": name, "base_url": f"https://{name}.example", "api": "openai"}
            for name in ("offline", "vision", "third")]
    def catalog(url, **kwargs):
        if url == "https://offline.example/models":
            return Mock(status_code=503)
        return Mock(status_code=200, json=lambda: {"data": [{"id": "camera-model"}, {"id": "other"}]})
    request = Mock(side_effect=catalog)
    monkeypatch.setattr(vlm_providers.requests, "get", request)
    assert client.post(settings, json={"providers": rows}).is_success
    assert runtime["provider"] == "vision" and runtime["model_id"] == "camera-model"
    assert [c.args[0] for c in request.call_args_list] == ["https://offline.example/models", "https://vision.example/models"]
    state.is_running = True
    assert client.post(settings, json={"providers": []}).status_code == 409
    assert runtime["provider"] == "vision"
    state.is_running = False
    assert client.post(settings, json={"providers": rows[:1]}).is_success
    assert client.get(settings).json()["providers"][0]["id"] == "offline"
    assert not runtime["model_id"] and not runtime["provider"]
    assert client.post(settings, json={"providers": []}).is_success
    reloaded = config._load()
    monkeypatch.setattr(config, "CONFIG", reloaded)
    restarted = {k: reloaded["vlm_" + k] for k in runtime}
    monkeypatch.setattr(routes_experiment.vlm_service, "vlm_node_config", restarted)
    assert client.get(settings).json()["providers"] == []
    assert not any(restarted[k] for k in ("provider", "model_id", "base_url", "api_key"))
    assert client.get("/api/experiment/vlm/models").json()["models"] == []
    for endpoint in ("/api/vlm/read", "/api/experiment/toggle?run=true"):
        response = client.post(endpoint, json={"cam_id": "cam2"})
        assert response.status_code == 400 and "No VLM model selected" in response.json()["detail"]
    assert client.post(settings, json={"providers": rows[1:]}).is_success
    assert restarted["provider"] == "vision" and restarted["model_id"] == "camera-model"
