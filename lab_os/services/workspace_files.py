"""Which chat session created which agent-workspace file, and age-based cleanup.

The agent writes scripts, plots and exports into ``agent_workspace``. Two
mechanisms keep that folder from growing without bound:

* Session ownership. ``logs/session_files.jsonl`` records, one JSON object per
  line, the files a chat session *created*: ``{"session_id", "path", "source",
  "ts"}`` with ``path`` relative to the workspace (POSIX). The agent service
  records files its ``write`` tool creates; this module records files a
  ``tool_run_script`` run creates (and its result record). Deleting the chat
  session deletes them (``lab_agent/agent_runtime/workspace_files.js``).
  Editing or overwriting an existing file never transfers ownership.
* Retention. Files under ``exports/``, ``scripts/results/`` and ``drafts/``
  older than ``workspace_retention_days`` (``config.local.json``, default 30,
  ``0`` turns it off) are deleted at backend start and then every 24 hours.
  Scripts themselves, ``plans/``, ``skills/``, ``imports/`` and ``logs/`` are
  never deleted by age.

Only paths inside ``TRACKED_DIRS`` are recorded or deleted.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent_workspace"
MANIFEST_NAME = "logs/session_files.jsonl"
TRACKED_DIRS = ("scripts", "exports", "drafts")
RETENTION_DIRS = ("exports", "scripts/results", "drafts")
DEFAULT_RETENTION_DAYS = 30
SWEEP_INTERVAL_SEC = 24 * 3600

_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()


def _manifest(workspace: Path) -> Path:
    return workspace / MANIFEST_NAME


def tracked_path(workspace: Path, candidate: Path) -> str | None:
    """Workspace-relative POSIX path, or None when outside ``TRACKED_DIRS``."""
    try:
        rel = Path(os.path.realpath(candidate)).relative_to(os.path.realpath(workspace))
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) < 2 or parts[0] not in TRACKED_DIRS or ".." in parts:
        return None
    return rel.as_posix()


def snapshot(workspace: Path = WORKSPACE) -> set[str]:
    """Every file currently under ``TRACKED_DIRS`` (workspace-relative)."""
    found: set[str] = set()
    for name in TRACKED_DIRS:
        base = workspace / name
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and not path.is_symlink():
                rel = tracked_path(workspace, path)
                if rel:
                    found.add(rel)
    return found


def record(session_id: str, paths, source: str, workspace: Path = WORKSPACE) -> list[str]:
    """Append ownership lines for ``paths`` (absolute or workspace-relative)."""
    session_id = str(session_id or "").strip()
    if not session_id:
        return []
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    lines, kept = [], []
    for item in paths:
        candidate = Path(item)
        if not candidate.is_absolute():
            candidate = workspace / candidate
        rel = tracked_path(workspace, candidate)
        if rel is None:
            continue
        kept.append(rel)
        lines.append(json.dumps({"session_id": session_id, "path": rel,
                                 "source": source, "ts": stamp}, ensure_ascii=False))
    if lines:
        manifest = _manifest(workspace)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        with _lock, manifest.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return kept


def _entries(workspace: Path) -> list[dict]:
    try:
        raw = _manifest(workspace).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("session_id") and entry.get("path"):
            out.append(entry)
    return out


def _prune_missing(workspace: Path) -> int:
    """Drop manifest lines whose file no longer exists."""
    with _lock:
        entries = _entries(workspace)
        keep = [entry for entry in entries if (workspace / entry["path"]).is_file()]
        if len(keep) == len(entries):
            return 0
        text = "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in keep)
        _manifest(workspace).write_text(text, encoding="utf-8")
        return len(entries) - len(keep)


def retention_days() -> float:
    try:
        from config import get  # noqa: PLC0415

        return float(get("workspace_retention_days", DEFAULT_RETENTION_DAYS))
    except (TypeError, ValueError, ImportError):
        return float(DEFAULT_RETENTION_DAYS)


def sweep_expired(days: float | None = None, *, now: float | None = None,
                  workspace: Path = WORKSPACE) -> list[str]:
    """Delete files in ``RETENTION_DIRS`` older than ``days``; return their paths."""
    days = retention_days() if days is None else float(days)
    if days <= 0:
        return []
    cutoff = (time.time() if now is None else now) - days * 86400
    removed = []
    for name in RETENTION_DIRS:
        base = workspace / name
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            if tracked_path(workspace, path) is None:
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed.append(path.relative_to(workspace).as_posix())
            except OSError as exc:
                print(f"[Workspace] could not remove {path}: {exc}")
    _prune_missing(workspace)
    return removed


def _loop():
    while not _stop.is_set():
        try:
            removed = sweep_expired()
            if removed:
                print(f"[Workspace] removed {len(removed)} expired file(s)")
        except Exception as exc:  # noqa: BLE001 - housekeeping never stops the backend
            print(f"[Workspace] retention sweep failed: {exc}")
        _stop.wait(SWEEP_INTERVAL_SEC)


def start():
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="workspace-retention", daemon=True)
    _thread.start()


def stop():
    _stop.set()
