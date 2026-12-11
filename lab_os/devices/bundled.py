"""Read-only bundled DC driver manifests.

These manifests are shipped with Lab OS and are descriptive: the trusted
Python runtime remains responsible for hotplug, safety interlocks and the
actual command execution. Agents may inspect them but cannot edit them through
the instrument APIs.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

MANIFEST_DIR = Path(__file__).resolve().parent / "manifests"


class ManifestError(ValueError):
    pass


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"could not read bundled manifest {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"bundled manifest {path.name} must be an object")
    for key in ("driver_id", "adapter", "vendor", "model", "kind", "channels"):
        if key not in data:
            raise ManifestError(f"bundled manifest {path.name} is missing {key}")
    data.setdefault("trust", "bundled")
    data.setdefault("validation", "bundled_prevalidated")
    data.setdefault("display_name", data["model"])
    data.setdefault("control_eligible", False)
    return data


def list_manifests() -> list[dict]:
    if not MANIFEST_DIR.is_dir():
        return []
    return [_read(path) for path in sorted(MANIFEST_DIR.glob("*.json"))]


def get_manifest(adapter: str) -> dict | None:
    for manifest in list_manifests():
        if manifest.get("adapter") == adapter:
            return manifest
    return None


def adapters() -> set[str]:
    return {str(manifest["adapter"]) for manifest in list_manifests()}


def require_manifest(adapter: str) -> dict:
    manifest = get_manifest(adapter)
    if manifest is None:
        raise ManifestError(f"unknown bundled DC adapter: {adapter}")
    return manifest
