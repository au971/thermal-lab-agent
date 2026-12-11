"""Run agent-authored Python scripts inside the agent workspace.

The agent uses this sandbox for any code it writes: instrument protocol
exploration, data preparation, statistics, plotting and packaging. Write the
script under ``agent_workspace/scripts`` and run it here.

This is deliberately not a general shell.  The runner:

* accepts only ``.py`` files under ``agent_workspace/scripts`` (no absolute
  paths, no traversal, no symlinks);
* statically rejects references to credential files;
* executes with ``python -I`` and a Python audit hook that blocks writes
  outside ``agent_workspace`` and opening credential files;
* strips the backend auth token and other config from the child environment;
* captures bounded stdout/stderr, enforces a timeout, and stores a JSON record.

Network access and subprocesses are allowed (instrument vendor tools, data
downloads). A subprocess does not inherit the audit hook, so the write limit is
an accident boundary for the script's own Python code only; the operating
system user is shared and this is not hostile-code isolation. Hardware safety
is enforced below the agent (device leases, safety envelope, watchdog).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

from services import workspace_files

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent_workspace"
SCRIPT_ROOT = WORKSPACE / "scripts"
RESULT_ROOT = SCRIPT_ROOT / "results"
LOG_PATH = WORKSPACE / "logs" / "scripts.log"

MAX_SCRIPT_BYTES = 200_000
MAX_OUTPUT_CHARS = 100_000
SECRET_MARKERS = ("auth-token", "model-config", "config.local", ".env")

# Audit hook installed before the script runs.  Python audit hooks cannot
# be removed once installed, so code inside the script cannot drop it.
_AUDIT_WRAPPER = r"""
import os, runpy, sys

workspace = os.path.realpath(os.environ["LAB_OS_AGENT_WORKSPACE"])
script_root = os.path.realpath(os.environ["LAB_OS_SCRIPT_ROOT"])
secret_markers = ("auth-token", "model-config", "config.local")

def _inside(path):
    return path == workspace or path.startswith(workspace + os.sep)

def _pathlike(value):
    return isinstance(value, (str, bytes, os.PathLike))

def _hook(event, args):
    if event == "open":
        path = args[0]
        if not path or not _pathlike(path):
            return
        candidate = os.path.realpath(os.fspath(path))
        lowered = candidate.lower()
        if (any(marker in lowered for marker in secret_markers)
                or os.path.basename(lowered) == ".env"):
            raise PermissionError("scripts may not open credential files")
        mode = args[1]
        flags = args[2] if len(args) > 2 else None
        writing = False
        if isinstance(mode, str):
            writing = any(flag in mode for flag in ("w", "a", "x", "+"))
        elif isinstance(flags, int):
            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        if writing and not _inside(candidate):
            raise PermissionError(
                "scripts may only write under agent_workspace"
            )
    elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.rename", "os.replace",
                   "os.link", "os.symlink"):
        for path in args[:2]:
            # mkdir(path, mode) and unlink(path, dir_fd) pass non-path values in
            # the argument list; only real paths are checked.
            if not path or not _pathlike(path):
                continue
            if not _inside(os.path.realpath(os.fspath(path))):
                raise PermissionError(
                    "scripts may only change paths under agent_workspace"
                )

sys.addaudithook(_hook)
script = sys.argv[1]
sys.argv = [script] + sys.argv[2:]
runpy.run_path(script, run_name="__main__")
"""


class ScriptError(ValueError):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_script(path: str) -> Path:
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        raise ScriptError("script path is required")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ScriptError("script path must be relative to agent_workspace/scripts")
    candidate = (SCRIPT_ROOT / raw).resolve()
    if not _inside(SCRIPT_ROOT.resolve(), candidate):
        raise ScriptError("script path escapes agent_workspace/scripts")
    if candidate.is_symlink():
        raise ScriptError("symlinked scripts are not allowed")
    if candidate.suffix.lower() != ".py":
        raise ScriptError("only .py scripts can run")
    if not candidate.is_file():
        raise ScriptError(f"unknown script: {raw}")
    if candidate.stat().st_size > MAX_SCRIPT_BYTES:
        raise ScriptError(f"script is larger than {MAX_SCRIPT_BYTES} bytes")
    return candidate


def _static_scan(candidate: Path) -> None:
    text = candidate.read_text(encoding="utf-8", errors="replace")
    lowered = text.lower()
    for marker in SECRET_MARKERS:
        if marker == ".env":
            # A bare substring check rejects `os.environ`; only flag a real
            # path-like token (.env at a boundary).
            if re.search(r"(?<![\w.])\.env(?![\w])", lowered):
                raise ScriptError("script references protected path '.env'")
            continue
        if marker in lowered:
            raise ScriptError(f"script references protected path '{marker}'")


def list_scripts() -> list[dict]:
    if not SCRIPT_ROOT.exists():
        return []
    items = []
    for path in sorted(SCRIPT_ROOT.rglob("*.py")):
        if RESULT_ROOT in path.parents:
            continue
        try:
            stat = path.stat()
            rel = path.relative_to(SCRIPT_ROOT).as_posix()
        except OSError:
            continue
        items.append({
            "path": rel,
            "size_bytes": stat.st_size,
            "modified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                         time.gmtime(stat.st_mtime)),
        })
    return items


def _child_env() -> dict:
    keep = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    cache = WORKSPACE / ".cache"
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        # matplotlib and tempfile must stay writable inside the workspace; the
        # audit hook forbids writes elsewhere.
        "TEMP": str(cache / "tmp"),
        "TMP": str(cache / "tmp"),
        "MPLCONFIGDIR": str(cache / "matplotlib"),
        "XDG_CACHE_HOME": str(cache),
        "LAB_OS_SCRIPT_ROOT": str(SCRIPT_ROOT),
        "LAB_OS_AGENT_WORKSPACE": str(WORKSPACE),
    })
    return env


def _script_resources(devices):
    """Validate ``devices`` (lease resources or aliases such as ``dc:CH1``)."""
    from services import leases  # noqa: PLC0415

    resources = []
    for item in devices or []:
        text = str(item or "").strip()
        mapped = leases.resources_from_declared([text])
        if not mapped and leases.RESOURCE_RE.match(text):
            mapped = [text]
        if not mapped:
            raise ScriptError(f"unknown device for a lease: {text!r}")
        resources.extend(r for r in mapped if r not in resources)
    return resources


def run_script(path: str, *, args: list[str] | None = None,
                     timeout_sec: int = 60, confirmed: bool = False,
                     operator: str = "agent", note: str = "",
                     devices: list[str] | None = None,
                     session_id: str = "") -> dict:
    """Run one agent script; ``devices`` are leased for the script's lifetime.

    With a ``session_id`` the files the run creates under scripts/, exports/
    and drafts/ (and its result record) are recorded as that chat session's,
    so deleting the session deletes them (``services.workspace_files``).
    """
    if confirmed is not True:
        raise ScriptError("running a script requires explicit confirmation")
    candidate = resolve_script(path)
    _static_scan(candidate)
    args = [str(item) for item in (args or [])]
    if len(args) > 20 or any(len(item) > 200 for item in args):
        raise ScriptError("at most 20 script arguments of 200 characters are allowed")
    if not 1 <= int(timeout_sec) <= 300:
        raise ScriptError("timeout_sec must be between 1 and 300")
    RESULT_ROOT.mkdir(parents=True, exist_ok=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / ".cache" / "tmp").mkdir(parents=True, exist_ok=True)
    (WORKSPACE / ".cache" / "matplotlib").mkdir(parents=True, exist_ok=True)

    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    resources = _script_resources(devices)
    lease = None
    if resources:
        from services import leases  # noqa: PLC0415
        lease = leases.Lease(resources, f"script:{run_id}", "script",
                             note=candidate.relative_to(SCRIPT_ROOT).as_posix())
    before = workspace_files.snapshot(WORKSPACE) if session_id else set()
    started = time.monotonic()
    timed_out = False
    error = ""
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-u", "-c", _AUDIT_WRAPPER,
             str(candidate), *args],
            cwd=str(SCRIPT_ROOT),
            env=_child_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(timeout_sec),
            shell=False,
        )
        exit_code = completed.returncode
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        error = f"script timed out after {timeout_sec}s"
    except Exception as exc:  # noqa: BLE001 - report launch failures as evidence
        exit_code = None
        stdout = ""
        stderr = ""
        error = f"could not start the script: {exc}"
    finally:
        if lease is not None:
            lease.release()
    duration_ms = int((time.monotonic() - started) * 1000)
    stdout = stdout[:MAX_OUTPUT_CHARS]
    stderr = stderr[:MAX_OUTPUT_CHARS]
    result = {
        "run_id": run_id,
        "script": candidate.relative_to(SCRIPT_ROOT).as_posix(),
        "args": args,
        "ok": (not timed_out and not error and exit_code == 0),
        "timed_out": timed_out,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "stdout": stdout,
        "stderr": stderr,
        "error": error,
        "operator": str(operator)[:120],
        "note": str(note)[:500],
        "devices": resources,
        "run_at": _now(),
    }
    result_path = RESULT_ROOT / f"{run_id}.json"
    try:
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        result["result_path"] = str(result_path)
    except OSError as exc:
        result["result_path"] = ""
        result["error"] = (result["error"] + "; " if result["error"] else "") + \
            f"could not write the result record: {exc}"
    try:
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(
                f"{_now()}\t{run_id}\t{result['ok']}\t{result['script']}\t"
                f"{duration_ms}ms\t{operator}\t{note}\n"
            )
    except OSError:
        pass
    if session_id:
        created = sorted(workspace_files.snapshot(WORKSPACE) - before)
        try:
            result["created_files"] = workspace_files.record(
                session_id, created, "script", WORKSPACE)
        except OSError as exc:
            print(f"[Scripts] could not record the files of {run_id}: {exc}")
    return result
