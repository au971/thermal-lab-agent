"""Small development supervisor for the Lab OS processes.

Starts the FastAPI backend, the power watchdog and the Node agent (and
optionally Vite), logs their output with prefixes, and restarts a process with
exponential backoff when it exits.  It is intentionally a
development/operations helper, not a hardware controller and not a replacement
for a Windows service manager.

The power watchdog (``power_watchdog.py``) runs by default, as in the
``deploy/dev/start_all_*`` launchers: it forces the supplies off if the
backend stops answering. It is listed last, so it is stopped last.

Usage:
    python tools/supervise.py
    python tools/supervise.py --frontend
    python tools/supervise.py --backend-only
    python tools/supervise.py --no-watchdog

Environment:
    LAB_OS_SUPERVISE_FRONTEND=1 also start `npm run dev` in lab_frontend
    LAB_OS_SUPERVISE_BACKOFF_SEC initial restart delay (default 2)
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


LAB_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = LAB_ROOT.parent
IS_WINDOWS = os.name == "nt"
MAX_BACKOFF_SEC = 30.0


@dataclass
class Service:
    name: str
    command: list[str]
    cwd: Path
    env: dict[str, str] = field(default_factory=dict)
    process: subprocess.Popen | None = None
    delay: float = 2.0
    stopping: bool = False


def _read_lines(service: Service, stream) -> None:
    try:
        for raw in iter(stream.readline, ""):
            line = raw.rstrip()
            if line:
                print(f"[{service.name}] {line}", flush=True)
    except Exception:
        pass


def _start(service: Service) -> None:
    env = os.environ.copy()
    env.update(service.env)
    service.process = subprocess.Popen(
        service.command,
        cwd=str(service.cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0,
    )
    print(f"[supervisor] started {service.name} pid={service.process.pid}", flush=True)
    threading.Thread(target=_read_lines, args=(service, service.process.stdout),
                     daemon=True).start()


def _stop(service: Service) -> None:
    service.stopping = True
    process = service.process
    if process is None or process.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=8)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def _python() -> str:
    venv = LAB_ROOT / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    return str(venv) if venv.exists() else sys.executable


def services(*, backend_only: bool, frontend: bool, backoff: float,
             watchdog: bool = True) -> list[Service]:
    python = _python()
    result = [
        Service("backend", [python, "main.py"], LAB_ROOT, delay=backoff),
    ]
    if not backend_only:
        result.append(Service("agent", ["node", "server.js"], REPO_ROOT / "lab_agent", delay=backoff))
        if frontend:
            result.append(Service(
                "frontend",
                ["npm.cmd" if IS_WINDOWS else "npm", "run", "dev"],
                REPO_ROOT / "lab_frontend",
                delay=backoff,
            ))
    if watchdog:
        result.append(Service("watchdog", [python, "power_watchdog.py"], LAB_ROOT, delay=backoff))
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend", action="store_true", help="also run Vite")
    parser.add_argument("--backend-only", action="store_true", help="do not run the agent")
    parser.add_argument("--no-watchdog", action="store_true",
                        help="do not run the independent power watchdog")
    parser.add_argument(
        "--backoff", type=float,
        default=float(os.environ.get("LAB_OS_SUPERVISE_BACKOFF_SEC", "2")),
        help="initial restart delay in seconds",
    )
    args = parser.parse_args(argv)
    if os.environ.get("LAB_OS_SUPERVISE_FRONTEND") == "1":
        args.frontend = True
    backoff = max(0.5, min(args.backoff, MAX_BACKOFF_SEC))
    running = services(backend_only=args.backend_only, frontend=args.frontend,
                       backoff=backoff, watchdog=not args.no_watchdog)
    stopping = threading.Event()

    def stop_all(*_args):
        stopping.set()
        for service in running:
            _stop(service)

    signal.signal(signal.SIGINT, stop_all)
    signal.signal(signal.SIGTERM, stop_all)
    try:
        for service in running:
            _start(service)
        while not stopping.wait(0.5):
            for service in running:
                if service.process is None or service.process.poll() is None:
                    continue
                code = service.process.returncode
                print(f"[supervisor] {service.name} exited ({code}); restarting in "
                      f"{service.delay:.1f}s", flush=True)
                time.sleep(service.delay)
                if stopping.is_set():
                    break
                service.delay = min(MAX_BACKOFF_SEC, max(backoff, service.delay * 2))
                _start(service)
    finally:
        stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
