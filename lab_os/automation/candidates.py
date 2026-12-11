"""Candidate helpers for agent-driven campaigns.

The agent picks every candidate. These helpers only check what it submits:
variable constraints and duplicate detection. No hardware, LLM or database.
"""

import json


CONSTRAINT_OPS = {"<=", "<", ">=", ">", "==", "!="}


def canonical_params(parameters):
    """Stable string used for duplicate detection and provenance hashes."""
    return json.dumps(parameters, sort_keys=True, separators=(",", ":"), allow_nan=False)


def passes_constraints(parameters, constraints):
    """Apply pre-run constraints expressed on a single variable.

    Constraints that reference a metric are evaluation-time constraints: they can
    only be checked after a run, so the generator leaves them to ingestion.
    """
    for constraint in constraints or []:
        if not isinstance(constraint, dict) or "variable" not in constraint:
            continue
        name = constraint.get("variable")
        if name not in parameters:
            continue
        op = constraint.get("op")
        if op not in CONSTRAINT_OPS:
            continue
        actual = parameters[name]
        expected = constraint.get("value")
        try:
            if op == "<=":
                ok = actual <= expected
            elif op == "<":
                ok = actual < expected
            elif op == ">=":
                ok = actual >= expected
            elif op == ">":
                ok = actual > expected
            elif op == "==":
                ok = actual == expected
            else:
                ok = actual != expected
        except TypeError:
            ok = False
        if not ok:
            return False
    return True
