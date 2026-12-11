"""Derive a campaign design from an objective, constraints and plant limits.

The service exists so a human (or the agent) does not have to hand-narrow a
search region.  It takes the process, the objective and the constraints, scans
the plant model over the safe envelope, and returns variable domains that
actually contain feasible candidates, or refuses with the evidence.

It never starts a campaign and never relaxes a safety limit.  The output is a
manifest the operator can inspect, edit and approve through the existing
campaign API.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from automation import feasibility, processes


class DesignError(ValueError):
    """The constraints and the safe envelope have no feasible design."""


@dataclass
class DesignResult:
    manifest: dict
    rationale: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    samples: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "manifest": self.manifest,
            "rationale": self.rationale,
            "warnings": self.warnings,
            "samples": self.samples,
            "process": {
                "kind": self.manifest["template"]["kind"],
                "title": processes.require(self.manifest["template"]["kind"]).title,
            },
        }


METRIC_ALIASES = {
    "target_c": ("final_temp_c", "max_temp_c"),
    "max_temp_c": ("max_temp_c", "final_temp_c"),
    "final_temp_c": ("final_temp_c", "max_temp_c"),
}


def _linspace(lower: float, upper: float, count: int) -> list[float]:
    if count <= 1 or upper <= lower:
        return [round((lower + upper) / 2.0, 3)]
    step = (upper - lower) / (count - 1)
    return [round(lower + step * index, 3) for index in range(count)]


def _shrunk(lower: float, upper: float, op: str, expected: float) -> tuple[float, float]:
    if op in (">=", ">"):
        return max(lower, expected + (0.01 if op == ">" else 0.0)), upper
    if op in ("<=", "<"):
        return lower, min(upper, expected - (0.01 if op == "<" else 0.0))
    if op == "==":
        return max(lower, expected), min(upper, expected)
    return lower, upper


def _objective_metrics(objective: dict) -> set[str]:
    metrics = set()
    if objective.get("metric"):
        metrics.add(str(objective["metric"]))
    for term in objective.get("terms") or []:
        if term.get("metric"):
            metrics.add(str(term["metric"]))
    return metrics


def _power_relevant(objective: dict, constraints: list) -> bool:
    metrics = _objective_metrics(objective)
    metrics.update(str(item.get("metric")) for item in constraints if item.get("metric"))
    return any(
        metric in ("mean_power_w", "peak_power_w", "duration_sec")
        for metric in metrics
    )


def _sample_grid(manifest: dict, points: list[dict]) -> dict:
    """Evaluate candidates against the plant model; return feasible bounds."""
    feasible_rows = []
    uncertain = 0
    reasons = []
    for candidate in points:
        result = feasibility.check(manifest, candidate)
        if result.status == "feasible":
            feasible_rows.append(candidate["parameters"])
        elif result.status == "uncertain":
            uncertain += 1
        elif result.reasons:
            reasons.extend(result.reasons)
    return {
        "tested": len(points),
        "feasible": len(feasible_rows),
        "uncertain": uncertain,
        "rows": feasible_rows,
        "reasons": list(dict.fromkeys(reasons))[:6],
    }


def _bounds(rows: list[dict], name: str) -> tuple[float | None, float | None]:
    values = [float(row[name]) for row in rows if row.get(name) is not None]
    if not values:
        return None, None
    return min(values), max(values)


def _thermal_manifest(request: dict):
    template = dict(request.get("template") or {})
    safety = dict(template.get("safety") or {})
    limits = request.get("limits") or {}
    max_power = safety.get("max_power_w", limits.get("max_power_w"))
    if max_power is None:
        raise DesignError("template.safety.max_power_w is required for thermal design")
    max_power = float(max_power)
    if max_power <= 0:
        raise DesignError("max_power_w must be positive")
    max_temp = float(safety.get("max_temp_c") or limits.get("max_temp_c") or 90.0)
    if max_temp <= 25:
        raise DesignError("max_temp_c must be above ambient")
    template["kind"] = "thermal_spec"
    template["safety"] = {"max_power_w": max_power, "max_temp_c": max_temp}
    return template, max_power, max_temp


def _design_thermal(request: dict) -> DesignResult:
    template, max_power, max_temp = _thermal_manifest(request)
    objective = dict(request.get("objective") or {})
    constraints = list(request.get("constraints") or [])
    request_variables = {item.get("name") for item in request.get("variables") or []}
    rationale = [
        f"Safe power envelope from template safety: 0-{max_power:g} W",
        f"Safe temperature ceiling: {max_temp:g} °C",
    ]
    warnings = []
    lower, upper = 30.0, max_temp - 5.0
    power_lower, power_upper = max(1.0, max_power * 0.25), max_power
    for constraint in constraints:
        variable = constraint.get("variable")
        if variable == "target_c":
            lower, upper = _shrunk(lower, upper, constraint["op"], float(constraint["value"]))
            continue
        if variable == "max_power_w":
            power_lower, power_upper = _shrunk(
                power_lower, power_upper, constraint["op"], float(constraint["value"])
            )
            power_upper = min(power_upper, max_power)
            continue
        metric = constraint.get("metric")
        if not metric:
            continue
        if metric in METRIC_ALIASES:
            lower, upper = _shrunk(lower, upper, constraint["op"], float(constraint["value"]))
        elif metric in ("mean_power_w", "peak_power_w"):
            power_lower, power_upper = _shrunk(
                power_lower, power_upper, constraint["op"], float(constraint["value"])
            )
            power_upper = min(power_upper, max_power)
        elif metric.startswith("hold_"):
            warnings.append(
                f"constraint on {metric} is checked after a run; it cannot narrow the pre-run domain"
            )
    lower = max(lower, 30.0)
    upper = min(upper, max_temp - 5.0)
    if upper <= lower:
        raise DesignError(
            f"temperature constraints leave no range within the safe ceiling "
            f"({lower:g} °C .. {upper:g} °C)"
        )
    if power_upper <= power_lower:
        raise DesignError("power constraints leave no range within the safety limit")

    include_power = _power_relevant(objective, constraints) or "max_power_w" in request_variables
    fixed_power = power_upper
    targets = _linspace(lower, upper, 9)
    powers = [fixed_power] if not include_power else _linspace(power_lower, power_upper, 6)
    points = [
        {"candidate_id": f"s{index:04d}",
         "parameters": {"target_c": target, "max_power_w": power, "ramp_sec": 120.0}}
        for index, (target, power) in enumerate((t, p) for t in targets for p in powers)
    ]
    manifest = {"template": template, "constraints": constraints}
    sampled = _sample_grid(manifest, points)
    if sampled["feasible"] == 0:
        if sampled["uncertain"] == sampled["tested"]:
            warnings.append(
                "no active thermal profile was available, so the range is unverified; "
                "the queue will still preflight every candidate"
            )
            feasible_rows = [point["parameters"] for point in points]
            sampled["rows"] = feasible_rows
        else:
            detail = "; ".join(sampled["reasons"]) or "every sampled point was rejected"
            raise DesignError(f"no feasible thermal region: {detail}")

    target_lower, target_upper = _bounds(sampled["rows"], "target_c")
    if target_lower is None or target_upper is None:
        raise DesignError("no feasible target range could be derived")
    variables = [{
        "name": "target_c", "type": "float", "unit": "C",
        "lower": round(target_lower, 2), "upper": round(target_upper, 2),
    }]
    if include_power:
        sampled_power_lower, sampled_power_upper = _bounds(sampled["rows"], "max_power_w")
        if sampled_power_lower is None:
            raise DesignError("no feasible power range could be derived")
        variables.append({
            "name": "max_power_w", "type": "float", "unit": "W",
            "lower": round(sampled_power_lower, 2), "upper": round(sampled_power_upper, 2),
            })
    rationale.append(
        f"Feasible target range after plant-model scan: "
        f"{target_lower:.1f}-{target_upper:.1f} °C ({sampled['feasible']}/{sampled['tested']} points)"
    )
    if include_power:
        rationale.append(
            f"Power is searched because the objective/constraint mentions power; "
            f"range {variables[1]['lower']}-{variables[1]['upper']} W"
        )
    return _finish(request, template, objective, constraints, variables, rationale, warnings, sampled)


def _finish(request, template, objective, constraints, variables, rationale, warnings, sampled):
    if not objective.get("metric") and not objective.get("terms"):
        raise DesignError("objective.metric or objective.terms is required")
    if not template.get("cam_id") or not template.get("plan_id"):
        raise DesignError("template.cam_id and template.plan_id are required")
    budget_request = request.get("budget") or {}
    budget_hint = int(budget_request.get("max_runs") or 20)
    budget_hint = max(len(variables) + 2, budget_hint)
    template.setdefault("baseline_sec", 10)
    template.setdefault("ramp_sec", 120)
    template.setdefault("hold_sec", 120)
    process = processes.require(template["kind"])
    required = list(template.get("required_capabilities") or [])
    defaults = list(process.required_capabilities)
    if template["kind"] == "thermal_spec":
        defaults += ["set_output", "capture_frame"]
    for capability in defaults:
        if capability not in required:
            required.append(capability)
    if required:
        template["required_capabilities"] = required
    manifest = {
        "objective": objective,
        "variables": variables,
        "constraints": constraints,
        "budget": {"max_runs": budget_hint},
        "template": template,
        "autonomy": {"approval": "campaign"},
    }
    if request.get("stopping"):
        manifest["stopping"] = request["stopping"]
    rationale.append(
        f"Budget {budget_hint} runs over {len(variables)} variable(s); "
        "the agent picks each candidate"
    )
    return DesignResult(
        manifest=manifest,
        rationale=rationale,
        warnings=warnings,
        samples={
            "tested": sampled["tested"], "feasible": sampled["feasible"],
            "uncertain": sampled["uncertain"],
        },
    )


def design_campaign(request: dict) -> DesignResult:
    kind = str((request.get("template") or {}).get("kind") or request.get("process_kind") or "thermal_spec")
    if kind == "thermal_spec":
        return _design_thermal(request)
    raise DesignError(
        f"no design rules for process '{kind}'; supply an explicit manifest instead"
    )


def describe_designers() -> list[dict]:
    return [
        {"kind": "thermal_spec", "variables": ["target_c", "max_power_w"]},
    ]
