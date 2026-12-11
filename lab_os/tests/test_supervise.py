import importlib.util
import sys
from pathlib import Path

SUPERVISE = Path(__file__).resolve().parents[1] / "tools" / "supervise.py"


def _supervise():
    name = "supervise_under_test"
    spec = importlib.util.spec_from_file_location(name, SUPERVISE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _names(services):
    return [service.name for service in services]


def test_watchdog_runs_by_default_and_is_stopped_last():
    supervise = _supervise()
    started = supervise.services(backend_only=False, frontend=True, backoff=2)
    assert _names(started) == ["backend", "agent", "frontend", "watchdog"]
    watchdog = started[-1]
    assert watchdog.command[-1] == "power_watchdog.py"
    assert watchdog.cwd == supervise.LAB_ROOT


def test_backend_only_still_runs_the_watchdog():
    supervise = _supervise()
    assert _names(supervise.services(backend_only=True, frontend=False, backoff=2)) == [
        "backend", "watchdog"]


def test_watchdog_can_be_turned_off():
    supervise = _supervise()
    started = supervise.services(backend_only=False, frontend=False, backoff=2, watchdog=False)
    assert _names(started) == ["backend", "agent"]
