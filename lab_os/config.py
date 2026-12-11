"""Hardware/deployment config loader with per-machine overrides."""

import json
import os
import tempfile
import threading

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_DEFAULTS = {

    "power_usb_vid": 62700,
    "power_usb_pid": 5168,

    "visa_resource_name": "",

    "thermal_heater_resistance_ohm": [1, 100],
    "power_active_device": "spd3303c",
    "mp711057_port": "",
    "mp711057_baud": 115200,

    "camera_sources": {
        "cam1": 0, "cam2": 1, "cam3": 2, "cam4": 3, "cam5": 4, "cam6": 5,
    },

    "cam_rotation": {"cam1": 0, "cam2": 0, "cam3": 0, "cam4": 0, "cam5": 0, "cam6": 0},

    "cam_names": {"cam1": "Cam 1", "cam2": "Cam 2", "cam3": "Cam 3", "cam4": "Cam 4", "cam5": "Cam 5", "cam6": "Cam 6"},

    "cam_units": {"cam1": "°C", "cam2": "°C", "cam3": "°C", "cam4": "°C", "cam5": "°C", "cam6": "°C"},

    "camera_format": {
        "cam2": {"fourcc": "MJPG", "width": 2560, "height": 1440, "fps": 30},
    },

    "vlm_provider": "1",
    "vlm_model_id": "",
    "vlm_base_url": "",
    "vlm_api_key": "",
    "vlm_api": "openai",

    "jasper_port": "COM6",
    "jasper_baud": 115200,
    "jasper_serial_number": "",
    "jasper_wavelength_nm": 1030,
    "jasper_max_power_w": 30.0,
    "jasper_poll_interval_sec": 1.0,
}

_ENDPOINTS_PATH = os.path.join(os.path.dirname(_BASE_DIR), "shared", "endpoints.json")
_ENDPOINT_ENV = {
    "backend_url": "LAB_BACKEND_URL",
    "agent_url": "LAB_AGENT_URL",
    "frontend_url": "LAB_FRONTEND_URL",
}


def _endpoint_defaults() -> dict:
    """Service URLs from shared/endpoints.json (also read by Node and Vite)."""
    with open(_ENDPOINTS_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {key: str(data[key]).rstrip("/") for key in _ENDPOINT_ENV}


def _load() -> dict:
    cfg = dict(_DEFAULTS)
    cfg.update(_endpoint_defaults())
    local_path = os.path.join(_BASE_DIR, "config.local.json")
    if os.path.exists(local_path):
        try:
            with open(local_path, "r", encoding="utf-8") as f:
                overrides = json.load(f)
            if isinstance(overrides, dict):
                cfg.update(overrides)
        except Exception as e:
            print(f"[Config] Failed to read config.local.json, falling back to defaults: {e}")
    return cfg

CONFIG = _load()
_write_lock = threading.Lock()

def get(key, default=None):

    return CONFIG.get(key, default)

def set_configs(values):
    """Commit related settings in one file replacement before publishing them."""
    local_path = os.path.join(_BASE_DIR, "config.local.json")
    with _write_lock:
        if os.path.exists(local_path):
            with open(local_path, "r", encoding="utf-8") as f:
                overrides = json.load(f)
        else:
            overrides = {}
        overrides.update(values)
        tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=_BASE_DIR, delete=False)
        try:
            with tmp:
                json.dump(overrides, tmp, ensure_ascii=False, indent=2)
            os.replace(tmp.name, local_path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
        CONFIG.update(values)

def set_config(key, value):
    try:
        set_configs({key: value})
    except Exception as e:
        print(f"[Config] Failed to persist {key}: {e}")


def endpoints() -> dict:
    """backend_url / agent_url / frontend_url: env var > config.local.json > shared/endpoints.json."""
    return {
        key: str(os.environ.get(env_name) or CONFIG.get(key)).rstrip("/")
        for key, env_name in _ENDPOINT_ENV.items()
    }


def backend_url() -> str:
    return endpoints()["backend_url"]


def agent_url() -> str:
    return endpoints()["agent_url"]


def backend_bind() -> tuple:
    """(host, port) the backend listens on, from backend_url; LAB_OS_HOST overrides the host."""
    from urllib.parse import urlsplit

    parts = urlsplit(backend_url())
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return os.environ.get("LAB_OS_HOST") or parts.hostname, port


def cors_origins() -> list:
    """Frontend + backend origins with localhost/127.0.0.1 aliases (LAB_OS_CORS_ORIGINS overrides)."""
    from urllib.parse import urlsplit

    raw = os.environ.get("LAB_OS_CORS_ORIGINS")
    if raw:
        return ["*"] if raw.strip() == "*" else [o.strip() for o in raw.split(",") if o.strip()]
    found = []
    urls = endpoints()
    for url in (urls["frontend_url"], urls["backend_url"]):
        parts = urlsplit(url)
        hosts = [parts.hostname]
        if parts.hostname in ("localhost", "127.0.0.1"):
            hosts = ["localhost", "127.0.0.1"] if parts.hostname == "localhost" else ["127.0.0.1", "localhost"]
        for host in hosts:
            origin = f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")
            if origin not in found:
                found.append(origin)
    return found
