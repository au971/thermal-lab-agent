"""Static import-graph guards for the backend layering.

* ``core``/``automation``/``services`` never import the HTTP layer (``api``).
* No import cycle at module top level anywhere in the backend packages.
* The temperature controller cluster has no cycle even counting the
  function-level (lazy) imports.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("automation", "core", "services", "devices", "instruments", "api",
            "lab_sdk")
TOP_MODULES = ("config", "database", "models", "schemas")


def _modules():
    mods = {}
    for package in PACKAGES:
        for path in (ROOT / package).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            name = ".".join(path.relative_to(ROOT).with_suffix("").parts)
            if name.endswith(".__init__"):
                name = name[: -len(".__init__")]
            mods[name] = path
    for name in TOP_MODULES:
        mods[name] = ROOT / f"{name}.py"
    return mods


MODULES = _modules()


def _imports(path, lazy):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = ast.walk(tree) if lazy else tree.body
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module
            for alias in node.names:
                yield f"{node.module}.{alias.name}"


def _graph(lazy, only=None):
    graph = {}
    for name, path in MODULES.items():
        if only and not only(name):
            continue
        graph[name] = {
            target for target in _imports(path, lazy)
            if target in MODULES and target != name and (not only or only(target))
        }
    return graph


def _cycles(graph):
    """Strongly connected components with more than one module (Tarjan)."""
    index, low, stack, on_stack, out = {}, {}, [], set(), []
    counter = [0]

    def visit(node):
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in graph[node]:
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            component = []
            while True:
                item = stack.pop()
                on_stack.discard(item)
                component.append(item)
                if item == node:
                    break
            if len(component) > 1:
                out.append(sorted(component))

    for node in graph:
        if node not in index:
            visit(node)
    return out


@pytest.mark.parametrize("layer", ["core", "automation", "services"])
def test_lower_layers_never_import_the_http_layer(layer):
    offenders = []
    for name, path in MODULES.items():
        if name == layer or name.startswith(layer + "."):
            for target in _imports(path, lazy=True):
                if target == "api" or target.startswith("api."):
                    offenders.append(f"{name} -> {target}")
    assert offenders == []


def test_no_top_level_import_cycles():
    assert _cycles(_graph(lazy=False)) == []


def test_temperature_controller_cluster_has_no_cycle_even_with_lazy_imports():
    def in_cluster(name):
        return name == "automation.controller" or name.startswith("automation.control.")

    assert _cycles(_graph(lazy=True, only=in_cluster)) == []


def test_controller_facade_does_not_re_export_live_state_or_device_seams():
    """Patching these on the facade would silently do nothing; they live on runtime."""
    from automation import controller
    from automation.control import runtime

    for name in ("_state", "_lock", "_stop_event", "_thread", "_last_result",
                 "_supervision_samples", "_agent_decisions", "_live_reading",
                 "power_ctrl", "lab_os_client", "get_video_manager", "time",
                 "DATA_DIR",
                 "_read_power", "_read_temp", "_energize", "_probe_resistance"):
        assert hasattr(runtime, name), name
        assert not hasattr(controller, name), name
