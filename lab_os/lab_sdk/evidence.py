"""Statistical evidence helpers for agent protocols.

The platform computes facts (n, mean, spread, SEM, tolerance); the agent
decides whether the evidence is sufficient and what to do next.
"""

import math
import statistics


def summarize(values, target=None, tolerance=None, min_repeats=1):
    clean = []
    for value in values or []:
        if type(value) in (int, float) and math.isfinite(value):
            clean.append(float(value))
    n = len(clean)
    result = {
        "n": n,
        "values": clean,
        "min": min(clean) if clean else None,
        "max": max(clean) if clean else None,
        "mean": statistics.fmean(clean) if clean else None,
        "stdev": statistics.stdev(clean) if n > 1 else None,
        "sem": (statistics.stdev(clean) / math.sqrt(n)) if n > 1 else None,
        "target": target,
        "tolerance": tolerance,
        "within_tolerance": None,
        "sufficient": False,
        "reasons": [],
    }
    if n == 0:
        result["reasons"].append("no valid observations")
        return result
    if n < int(min_repeats or 1):
        result["reasons"].append(f"need at least {min_repeats} observations; have {n}")
    if target is not None and tolerance is not None:
        result["within_tolerance"] = all(abs(value - float(target)) <= float(tolerance) for value in clean)
        if not result["within_tolerance"]:
            result["reasons"].append("one or more observations are outside the tolerance band")
    result["sufficient"] = not result["reasons"]
    return result
