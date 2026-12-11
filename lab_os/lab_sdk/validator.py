"""Static checks for agent-authored protocol source.

This is accident prevention, not a security boundary: the protocol runs in the
backend process. Protocols are ordinary Python -- functions, ``while``,
``try/except`` -- that talk to hardware only through ``lab``. They may import
a small set of pure modules; they cannot touch files, spawn processes, define
classes or reach interpreter internals.
"""

import ast

MAX_SOURCE_BYTES = 50000

ALLOWED_MODULES = {"math", "statistics", "random", "json", "time", "datetime", "numpy"}

FORBIDDEN_NAMES = {
    "__import__", "open", "exec", "eval", "compile", "globals", "locals",
    "getattr", "setattr", "delattr", "vars", "input", "breakpoint", "memoryview",
    "object", "type", "super", "exit", "quit", "os", "sys", "subprocess",
    "BaseException", "SystemExit", "KeyboardInterrupt", "GeneratorExit",
}
# File access through numpy, and frame/traceback escapes.
FORBIDDEN_ATTRIBUTES = {
    "load", "save", "savez", "savez_compressed", "savetxt", "loadtxt",
    "genfromtxt", "fromfile", "tofile", "fromregex", "memmap", "ctypeslib",
    "DataSource", "lib", "f_back", "f_globals", "f_locals", "f_builtins",
    "gi_frame", "gi_code", "cr_frame", "ag_frame", "tb_frame", "tb_next",
}
FORBIDDEN_NODES = (
    ast.ClassDef, ast.With, ast.AsyncWith, ast.AsyncFor, ast.AsyncFunctionDef,
    ast.Global, ast.Nonlocal, ast.Yield, ast.YieldFrom, ast.Await,
)


def _check_import(node, errors):
    if isinstance(node, ast.ImportFrom):
        if node.level:
            errors.append("relative imports are not allowed")
            return
        modules = [node.module or ""]
        for alias in node.names:
            if alias.name == "*":
                errors.append("'from ... import *' is not allowed")
            elif alias.name.startswith("_") or alias.name in FORBIDDEN_ATTRIBUTES:
                errors.append(f"importing '{alias.name}' is not allowed")
    else:
        modules = [alias.name for alias in node.names]
    for module in modules:
        parts = module.split(".")
        if any(part.startswith("_") or part in FORBIDDEN_ATTRIBUTES for part in parts[1:]):
            errors.append(f"import of '{module}' is not allowed")
        if parts[0] not in ALLOWED_MODULES:
            allowed = ", ".join(sorted(ALLOWED_MODULES))
            errors.append(f"import of '{module}' is not allowed (allowed: {allowed})")


def _check_handler(node, errors):
    if node.type is None:
        errors.append("a bare 'except:' would swallow a stop; catch Exception or a specific error")
        return
    names = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
    for name in names:
        if isinstance(name, ast.Name) and name.id == "BaseException":
            errors.append("'except BaseException' would swallow a stop; catch Exception instead")


def validate_protocol(source):
    """Return a list of human-readable problems (empty means accepted)."""
    if not isinstance(source, str) or not source.strip():
        return ["protocol source is empty"]
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        return [f"protocol source exceeds {MAX_SOURCE_BYTES} bytes"]
    try:
        tree = ast.parse(source, filename="<protocol>")
    except SyntaxError as exc:
        return [f"syntax error at line {exc.lineno}: {exc.msg}"]

    errors = []
    for node in ast.walk(tree):
        if isinstance(node, FORBIDDEN_NODES):
            errors.append(f"{type(node).__name__} is not allowed in a protocol")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            _check_import(node, errors)
        elif isinstance(node, ast.ExceptHandler):
            _check_handler(node, errors)
        elif isinstance(node, ast.FunctionDef) and node.name.startswith("_"):
            errors.append(f"function name '{node.name}' is not allowed")
        elif isinstance(node, ast.Name):
            if node.id.startswith("_"):
                errors.append(f"name '{node.id}' is not allowed")
            elif node.id in FORBIDDEN_NAMES:
                errors.append(f"name '{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                errors.append(f"attribute '{node.attr}' is not allowed")
            elif node.attr in FORBIDDEN_ATTRIBUTES:
                errors.append(f"attribute '{node.attr}' is not allowed")
    return list(dict.fromkeys(errors))
