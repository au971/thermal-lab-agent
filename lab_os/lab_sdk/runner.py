"""Execute a validated protocol with a line/time budget."""

import builtins
import importlib
import sys
import time
import types

from lab_sdk.errors import ProtocolBudgetExceeded, ProtocolError
from lab_sdk.validator import ALLOWED_MODULES, validate_protocol

_SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter",
    "float", "format", "frozenset", "int", "isinstance", "iter", "len", "list",
    "map", "max", "min", "next", "pow", "range", "repr", "reversed", "round",
    "set", "slice", "sorted", "str", "sum", "tuple", "zip",
    # Errors protocol code may raise or catch. BaseException-level ones (stop,
    # budget) are deliberately absent.
    "Exception", "ArithmeticError", "AssertionError", "IndexError", "KeyError",
    "LookupError", "RuntimeError", "StopIteration", "TimeoutError", "TypeError",
    "ValueError", "ZeroDivisionError",
)
SAFE_BUILTINS = {name: getattr(builtins, name) for name in _SAFE_BUILTIN_NAMES}
SAFE_BUILTINS.update({"True": True, "False": False, "None": None})


def _time_module(session):
    """``time`` for protocols: ``sleep`` is lab.wait, so a stop interrupts it."""
    shim = types.ModuleType("time")
    for name in ("time", "monotonic", "perf_counter", "strftime", "gmtime",
                 "localtime", "mktime", "struct_time"):
        setattr(shim, name, getattr(time, name))
    shim.sleep = lambda seconds: session.wait(seconds) and None
    return shim


def _importer(session):
    time_shim = _time_module(session)

    def restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = str(name).split(".")[0]
        if level or root not in ALLOWED_MODULES:
            raise ImportError(f"import of '{name}' is not allowed in a protocol")
        if root == "time":
            return time_shim
        module = importlib.import_module(name)
        return module if fromlist else importlib.import_module(root)

    return restricted_import


def run_protocol(source, session, max_seconds=7200, max_lines=200000):
    errors = validate_protocol(source)
    if errors:
        raise ProtocolError("protocol rejected: " + "; ".join(errors))
    code = compile(source, "<protocol>", "exec")
    deadline = time.monotonic() + max(0.1, float(max_seconds))
    lines = [0]

    def trace(frame, event, _arg):
        # Only budget the protocol source (including functions it defines);
        # controller/provider frames must never be interrupted here.
        if frame.f_code.co_filename != "<protocol>":
            return None
        if event == "line":
            lines[0] += 1
            if lines[0] > max_lines:
                raise ProtocolBudgetExceeded("protocol exceeded its step budget")
            if time.monotonic() > deadline:
                raise ProtocolBudgetExceeded("protocol exceeded its time budget")
        return trace

    protocol_builtins = {**SAFE_BUILTINS, "__import__": _importer(session)}
    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        env = {"__builtins__": protocol_builtins, "__name__": "protocol", "lab": session}
        exec(code, env, env)
    finally:
        sys.settrace(previous)
    return session.result()
