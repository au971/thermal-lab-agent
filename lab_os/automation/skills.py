"""Agent-authored reusable protocol skills.

A skill is a validated protocol source plus a small manifest. No registry
framework: one JSON file per skill under ``agent_workspace/skills``.
"""

import json
import re
from datetime import datetime
from pathlib import Path

from lab_sdk import validate_protocol

ROOT = Path("agent_workspace") / "skills"


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _slugify(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")
    return slug[:80] or "skill"


def _path(slug):
    return ROOT / f"{slug}.json"


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_skill(name, description, source, tags=None, variables=None):
    errors = validate_protocol(source)
    if errors:
        raise ValueError("Skill protocol rejected: " + "; ".join(errors))
    slug = _slugify(name)
    if not slug:
        raise ValueError("Skill name is required")
    existing = _read(_path(slug)) or {}
    now = _now()
    record = {
        "slug": slug,
        "name": str(name).strip(),
        "description": str(description or "").strip(),
        "source": source,
        "tags": [str(tag) for tag in (tags or [])],
        "variables": dict(variables or {}),
        "version": int(existing.get("version") or 0) + 1,
        "created_at": existing.get("created_at") or now,
        "updated_at": now,
        "last_runs": list(existing.get("last_runs") or [])[-20:],
    }
    ROOT.mkdir(parents=True, exist_ok=True)
    tmp = _path(slug).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_path(slug))
    return record


def get_skill(name_or_slug):
    slug = _slugify(name_or_slug)
    record = _read(_path(slug))
    if record is None:
        raise KeyError(f"Unknown skill '{name_or_slug}'")
    return record


def list_skills(query=None):
    if not ROOT.is_dir():
        return []
    query = str(query or "").strip().lower()
    rows = []
    for path in sorted(ROOT.glob("*.json")):
        record = _read(path)
        if not record:
            continue
        haystack = " ".join([
            record.get("name", ""), record.get("description", ""),
            " ".join(record.get("tags") or []),
        ]).lower()
        if query and query not in haystack:
            continue
        rows.append({
            "slug": record["slug"], "name": record["name"],
            "description": record.get("description"),
            "tags": record.get("tags") or [], "version": record.get("version"),
            "variables": list((record.get("variables") or {}).keys()),
            "updated_at": record.get("updated_at"),
            "last_runs": record.get("last_runs") or [],
        })
    return rows


def delete_skill(name_or_slug):
    path = _path(_slugify(name_or_slug))
    if not path.is_file():
        raise KeyError(f"Unknown skill '{name_or_slug}'")
    path.unlink()
    return {"status": "deleted", "slug": path.stem}


def record_skill_run(name_or_slug, run_id):
    try:
        record = get_skill(name_or_slug)
    except KeyError:
        return
    runs = [str(run_id)] + [item for item in record.get("last_runs") or []
                            if item != str(run_id)]
    record["last_runs"] = runs[:20]
    record["last_run_at"] = _now()
    record["updated_at"] = _now()
    ROOT.mkdir(parents=True, exist_ok=True)
    _path(record["slug"]).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8",
    )
