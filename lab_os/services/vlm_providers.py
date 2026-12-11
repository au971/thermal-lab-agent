"""Provider configuration owned by Lab OS temperature OCR."""
from urllib.parse import urlsplit

import requests
from config import get, set_configs


def providers(cfg):
    saved = get("vlm_providers")
    if saved is not None:
        return saved
    return [{"id": cfg["provider"], "base_url": cfg.get("base_url", ""),
             "api": cfg.get("api", "openai"), "api_key": cfg.get("api_key", "")}]


def public_settings(cfg):
    rows = [{"id": p["id"], "base_url": p["base_url"], "api": p["api"],
             "has_api_key": bool(p.get("api_key"))} for p in providers(cfg)]
    return {"status": "success", "providers": rows, "provider": cfg["provider"],
            "model_id": cfg["model_id"], "base_url": cfg["base_url"],
            "api": cfg["api"], "has_api_key": bool(cfg["api_key"])}


def connection(pid, url, protocol, key, previous):
    url = url.strip().rstrip("/")
    addr = urlsplit(url)
    if not pid or not addr.hostname or addr.scheme not in ("http", "https") or addr.username is not None or addr.query or addr.fragment:
        raise ValueError("Enter an HTTP or HTTPS Base URL for each provider.")
    if protocol not in ("anthropic", "openai"):
        raise ValueError("Unknown VLM protocol.")
    old = urlsplit(previous.get("base_url", ""))
    if not key and (old.scheme, old.netloc) == (addr.scheme, addr.netloc):
        key = previous.get("api_key")
    return {"id": pid, "base_url": url, "api": protocol, "api_key": key or ""}


def prepare_settings(cfg, settings, previous_providers):
    saved = {p["id"]: p for p in previous_providers}
    active = settings.provider or cfg["provider"]
    if settings.providers is not None:
        updated = {}
        for row in settings.providers:
            if row.id in updated:
                raise ValueError("Duplicate VLM provider ID.")
            updated[row.id] = connection(row.id, row.base_url, row.api, row.api_key, saved.get(row.id, {}))
        saved = updated
    elif settings.base_url or settings.api_key or settings.clear_api_key or settings.api:
        if not active:
            raise ValueError("Choose a VLM provider before editing its connection.")
        previous = saved.get(active, {})
        saved[active] = connection(active, settings.base_url or previous.get("base_url", ""),
                                   settings.api or previous.get("api", "openai"), settings.api_key, previous)
        if settings.clear_api_key:
            saved[active]["api_key"] = ""
    model_id = settings.model_id or cfg["model_id"]
    if settings.provider and active not in saved:
        raise ValueError("Unknown VLM provider.")
    if settings.providers is not None and active not in saved:
        active = model_id = ""
        for p in saved.values():
            models = discover(p, current_model=None)["models"]
            if models:
                active, model_id = p["id"], models[0]["id"]
                break
    if settings.model_id and not active:
        raise ValueError("Select a VLM provider for this model.")
    p = saved.get(active, {})
    current = {"provider": active, "model_id": model_id,
               "base_url": p.get("base_url", ""), "api": p.get("api", "openai"), "api_key": p.get("api_key", "")}
    return list(saved.values()), current


def apply_settings(cfg, settings, rows, current):
    if settings.providers is not None or any(cfg.get(k) != v for k, v in current.items()):
        set_configs({"vlm_providers": rows, **{"vlm_" + k: v for k, v in current.items()}})
        cfg.update(current)
    if settings.sample_interval is not None and settings.sample_interval > 0:
        cfg["sample_interval"] = settings.sample_interval


def require_selected_model(cfg):
    if not cfg.get("model_id"):
        raise ValueError("No VLM model selected. Configure a provider and choose a model under VLM Model before measuring temperature.")


def discover(p, current_model):
    models = {}
    error = None
    if p["base_url"]:
        base = p["base_url"].rstrip("/")
        headers = {}
        if p["api"] == "anthropic":
            if not base.endswith("/v1"):
                base += "/v1"
            headers["anthropic-version"] = "2023-06-01"
            if p["api_key"]:
                headers["x-api-key"] = p["api_key"]
        elif p["api_key"]:
            headers["Authorization"] = "Bearer " + p["api_key"]
        try:
            response = requests.get(base + "/models", headers=headers, timeout=8, allow_redirects=False)
            if response.status_code != 200:
                error = f"HTTP {response.status_code}"
            else:
                payload = response.json()
                entries = payload if isinstance(payload, list) else payload.get("data") or payload.get("models") or []
                for item in entries:
                    mid = item.get("id") if isinstance(item, dict) else item
                    if isinstance(mid, str) and mid:
                        models[mid] = (item.get("display_name") or item.get("name") or mid) if isinstance(item, dict) else mid
        except (requests.RequestException, ValueError, AttributeError):
            error = "Could not load models from this VLM provider."
    else:
        error = "No VLM base URL configured"
    if current_model:
        models.setdefault(current_model, current_model)
    result = {"status": "success", "models": [{"id": mid, "name": name} for mid, name in models.items()]}
    if error:
        result["error"] = error
    return result
