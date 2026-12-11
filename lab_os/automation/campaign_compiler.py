"""Compile a campaign candidate into the existing experiment-run spec.

There is no second controller here: the compiler produces the same declarative
spec that ``automation.runs.service.propose_spec`` already accepts.  Variable
values are substituted into the template; safety limits stay fixed in the
template and can never be widened by a candidate.
"""

import math
import re

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def _number(value, name):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"Campaign parameter '{name}' must be a finite number")
    return float(value)


def _substitute(value, parameters):
    if isinstance(value, str):
        whole = _PLACEHOLDER.fullmatch(value)
        if whole:
            name = whole.group(1)
            if name not in parameters:
                raise ValueError(f"Template placeholder '{name}' has no campaign variable")
            return parameters[name]

        def replace(match):
            name = match.group(1)
            if name not in parameters:
                raise ValueError(f"Template placeholder '{name}' has no campaign variable")
            return str(parameters[name])

        return _PLACEHOLDER.sub(replace, value)
    if isinstance(value, dict):
        return {key: _substitute(item, parameters) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute(item, parameters) for item in value]
    return value


def substitute(value, parameters):
    """Public placeholder substitution for other process templates."""
    return _substitute(value, parameters)


def step_budget(steps):
    """Public step-duration budget for other process templates."""
    return _step_budget(steps)


def _default_steps(template, parameters):
    # A fixed template value is the natural way to pin the target (for example
    # "find the lowest power that reaches 65 °C"); only fall back to requiring a
    # candidate variable when the template does not pin one.
    target = _number(
        parameters.get("target_c", template.get("target_c")),
        "target_c",
    )
    baseline = _number(template.get("baseline_sec", 10), "baseline_sec")
    if baseline < 0:
        raise ValueError("baseline_sec must be >= 0 (0 means no baseline step)")
    ramp = _number(parameters.get("ramp_sec", template.get("ramp_sec", 100)), "ramp_sec")
    hold = _number(parameters.get("hold_sec", template.get("hold_sec", 0)), "hold_sec")
    cool = _number(parameters.get("cool_sec", template.get("cool_sec", 0)), "cool_sec")
    steps = []
    if baseline > 0:
        steps.append({"type": "wait", "title": "Unpowered baseline", "duration_sec": baseline})
    steps.append({"type": "ramp_temp", "title": "Ramp to target", "target_c": target, "duration_sec": ramp})
    if hold > 0:
        steps.append({"type": "hold_temp", "title": "Hold at target", "target_c": target, "duration_sec": hold})
    if cool > 0:
        steps.append({"type": "cool", "title": "Unpowered cooling", "duration_sec": cool})
    return steps


def _step_budget(steps):
    total = 0.0
    for step in steps:
        until = step.get("until") or {}
        total += float(until.get("max_sec") or step.get("duration_sec") or 0)
    return total


def compile_experiment(campaign, candidate):
    """Return a ``propose_spec`` payload for one campaign candidate."""
    template = dict(campaign["manifest"].get("template") or {})
    if template.get("kind", "thermal_spec") != "thermal_spec":
        raise ValueError(f"Unsupported campaign template '{template.get('kind')}'")
    parameters = dict(candidate.get("parameters") or {})

    if "{{" in str(template.get("steps") or ""):
        steps = _substitute(template["steps"], parameters)
    elif template.get("steps"):
        steps = _substitute(template["steps"], parameters)
    else:
        steps = _default_steps(template, parameters)

    safety = dict(template.get("safety") or {})
    template_limit = safety.get("max_power_w")
    if "max_power_w" in parameters:
        requested = _number(parameters["max_power_w"], "max_power_w")
        if template_limit is not None and requested > float(template_limit):
            raise ValueError(
                f"candidate max_power_w={requested} exceeds template safety limit {template_limit}"
            )
        safety["max_power_w"] = requested
    if safety.get("max_power_w") is None:
        raise ValueError("Template safety.max_power_w or a max_power_w variable is required")

    max_temp = safety.get("max_temp_c")
    if max_temp is not None:
        for step in steps:
            target = step.get("target_c")
            if target is None:
                continue
            try:
                target_value = float(target)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Step target_c must be numeric: {target!r}") from exc
            if target_value > float(max_temp):
                raise ValueError(
                    f"step target_c={target_value} exceeds template safety limit {max_temp}"
                )

    cam_id = template.get("cam_id")
    if not cam_id:
        raise ValueError("Template cam_id is required")
    plan_id = template.get("plan_id")
    if not plan_id:
        raise ValueError("Template plan_id is required so the run has a chart")

    max_total_sec = template.get("max_total_sec")
    if max_total_sec is None:
        max_total_sec = max(30.0, _step_budget(steps) + 60.0)

    return {
        "name": _substitute(template.get("name") or
                            f"{campaign['name']} {candidate['candidate_id']}", parameters),
        "cam_id": cam_id,
        "steps": steps,
        "safety": safety,
        "sample_sec": _number(template.get("sample_sec", 10), "sample_sec"),
        "plan_id": plan_id,
        "channel": template.get("channel", "CH1"),
        "profile_name": template.get("profile_name"),
        "environment_note": template.get("environment_note"),
        "criterion": template.get("criterion", "steps_completed"),
        "max_attempts": int(template.get("max_attempts", 1)),
        "max_total_sec": float(max_total_sec),
        "request_id": f"campaign:{campaign['campaign_id']}:{candidate['candidate_id']}",
        "reviewer_provider": template.get("reviewer_provider"),
        "reviewer_model": template.get("reviewer_model"),
        "campaign_id": campaign["campaign_id"],
        "candidate_id": candidate["candidate_id"],
        "candidate_parameters": parameters,
    }
