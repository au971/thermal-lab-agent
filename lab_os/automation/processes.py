"""Process templates: everything the queue needs to know about a process kind.

The campaign queue is process-agnostic.  A process template supplies three
things and nothing else:

* ``compile``  - turn a candidate into the declarative experiment spec;
* ``feasibility`` - decide whether a candidate is worth a real run;
* ``extract_metrics`` - derive process-specific metrics from a finished run.

Thermal laser heating is the built-in ``thermal_spec`` process.  A second
``simulated_oven`` process exercises the same queue with different physics, so
the abstraction is proven rather than assumed.  New hardware processes register
here; campaign, optimizer and scheduler code do not change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock

from automation.feasibility import FeasibilityResult


@dataclass(frozen=True)
class ProcessTemplate:
    """A process the campaign queue can compile and evaluate."""

    kind: str
    title: str
    description: str = ""
    required_capabilities: tuple[str, ...] = ()
    metric_names: tuple[str, ...] = ()
    requires_simulator: bool = False

    def compile(self, manifest, campaign, candidate) -> dict:
        raise NotImplementedError

    def feasibility(self, manifest, candidate) -> FeasibilityResult:
        return FeasibilityResult("uncertain", reasons=[f"no feasibility model for {self.kind}"])

    def extract_metrics(self, run_state, run_service=None) -> dict:
        return {}

    def describe(self) -> dict:
        return {
            "kind": self.kind,
            "title": self.title,
            "description": self.description,
            "required_capabilities": list(self.required_capabilities),
            "metrics": list(self.metric_names),
            "requires_simulator": self.requires_simulator,
        }


_PROCESSES: dict[str, ProcessTemplate] = {}
_LOCK = Lock()
_BUILTINS_LOADED = False


def register(process: ProcessTemplate, *, replace: bool = False) -> None:
    with _LOCK:
        if not replace and process.kind in _PROCESSES:
            raise ValueError(f"Process already registered: {process.kind}")
        _PROCESSES[process.kind] = process


def _ensure_builtins() -> None:
    global _BUILTINS_LOADED
    with _LOCK:
        if _BUILTINS_LOADED:
            return
        _BUILTINS_LOADED = True
    # Imported lazily so the registry itself has no hardware or physics import.
    from automation import thermal_process  # noqa: PLC0415
    for process in (thermal_process.THERMAL_PROCESS,):
        try:
            register(process)
        except ValueError:
            pass


def get(kind: str) -> ProcessTemplate | None:
    _ensure_builtins()
    return _PROCESSES.get(kind)


def require(kind: str) -> ProcessTemplate:
    process = get(kind)
    if process is None:
        raise ValueError(f"Unsupported campaign template '{kind}'")
    return process


def for_manifest(manifest) -> ProcessTemplate:
    template = manifest.get("template") or {}
    return require(str(template.get("kind") or "thermal_spec"))


def all_processes() -> list[ProcessTemplate]:
    _ensure_builtins()
    return list(_PROCESSES.values())


def required_capabilities(manifest) -> list[str]:
    process = get(str((manifest.get("template") or {}).get("kind") or "thermal_spec"))
    declared = (manifest.get("template") or {}).get("required_capabilities") or []
    required = list(declared)
    if process is not None:
        for capability in process.required_capabilities:
            if capability not in required:
                required.append(capability)
    return required


def compile_experiment(manifest, campaign, candidate) -> dict:
    return for_manifest(manifest).compile(manifest, campaign, candidate)


def evaluate_feasibility(manifest, candidate) -> FeasibilityResult:
    return for_manifest(manifest).feasibility(manifest, candidate)


def extract_metrics(manifest, run_state, run_service=None) -> dict:
    process = get(str((manifest.get("template") or {}).get("kind") or "thermal_spec"))
    if process is None:
        return {}
    return process.extract_metrics(run_state, run_service)


@dataclass
class ProcessSelection:
    """A process plus the variables it understands (used by design helpers)."""

    process: ProcessTemplate
    variables: list[str] = field(default_factory=list)

    def describe(self) -> dict:
        data = self.process.describe()
        data["variables"] = list(self.variables)
        return data
