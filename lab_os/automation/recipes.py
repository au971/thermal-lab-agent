"""Compile an agent recipe (shape + parameters) into protocol source.

Every client (Pi/Web, MCP, CLI) sends the same recipe object; this module is
the single compiler, so a new shape or parameter never has to be implemented
twice. The shapes are thin sugar over the ``lab`` capabilities: they only
produce the protocol source that ``/api/protocols/run`` already executes.

Recipes record what was measured (``lab.science(observed=...)``) and never
decide accept/reject: the agent states the conclusion in the conversation,
where it knows the user's actual goal. A protocol written as code may still
call ``lab.decide`` itself.
"""

from __future__ import annotations


def _lit(value):
    """Python literal for the protocol sandbox (repr is exact for these types)."""
    return repr(value)


def _target(params):
    if params.get("target_c") is None or params.get("max_power_w") is None:
        raise ValueError("target recipes need target_c and max_power_w")
    args = [
        f"target_c={_lit(float(params['target_c']))}",
        f"max_power_w={_lit(float(params['max_power_w']))}",
        f"ramp_sec={_lit(float(params.get('ramp_sec', 300)))}",
        f"hold_sec={_lit(float(params.get('hold_sec', 0)))}",
        f"cool_sec={_lit(float(params.get('cool_sec', 0)))}",
        f"sample_sec={_lit(float(params.get('sample_sec', 10)))}",
        f"cam_id={_lit(str(params.get('cam_id') or 'cam2'))}",
        f"channel={_lit(str(params.get('channel') or 'CH1'))}",
    ]
    if params.get("profile_name"):
        args.append(f"profile_name={_lit(str(params['profile_name']))}")
    return ("run = lab.controlled_heat(\n    " + ",\n    ".join(args) + "\n)\n"
            "lab.science(\n"
            "    observed={\n"
            "        \"target_c\": run.get(\"target_c\"),\n"
            "        \"reached_at_sec\": run.get(\"target_reached_at_sec\"),\n"
            "        \"peak_temp_c\": run.get(\"peak_temp_c\"),\n"
            "        \"peak_at_sec\": run.get(\"peak_elapsed_sec\"),\n"
            "        \"overshoot_c\": run.get(\"overshoot_c\"),\n"
            "        \"final_temp_c\": run.get(\"final_temp_raw\"),\n"
            "        \"hold_min_temp_c\": run.get(\"hold_min_temp_c\"),\n"
            "        \"hold_max_temp_c\": run.get(\"hold_max_temp_c\"),\n"
            "        \"peak_power_w\": run.get(\"peak_power_w\"),\n"
            "        \"stop_reason\": run.get(\"stop_reason\"),\n"
            "        \"duration_sec\": run.get(\"total_duration_sec\"),\n"
            "    },\n"
            "    uncertainty=(run.get(\"uncertainty\") or {}).get(\"final_temp_c\"),\n"
            ")\n")


def _loop(params):
    if not list(params.get("rounds") or []):
        raise ValueError("loop recipes need at least one round")
    args = [
        f"rounds={_lit(list(params.get('rounds') or []))}",
        f"hardware={_lit(str(params.get('hardware') or 'vlm_only'))}",
        f"plan_id={_lit(params.get('plan_id'))}",
    ]
    for key in ("sample_interval_sec", "probe_interval_sec", "channel",
                "voltage", "current", "end_at"):
        if params.get(key) is not None:
            args.append(f"{key}={_lit(params[key])}")
    return ("child = lab.run_loop(\n    " + ",\n    ".join(args) + "\n)\n"
            "lab.science(observed=child.get(\"outcome\") or {})\n")


def _timed_loop_params(params):
    heat = float(params.get("heat_sec") or 0)
    cool = float(params.get("cool_sec") or 0)
    if heat <= 0 and cool <= 0:
        raise ValueError("timed recipes need a positive heat_sec or cool_sec")
    hardware = {
        "Start with DC": "dc", "Start with Laser": "laser",
        "Start with Both": "both", "Start VLM Only": "vlm_only",
    }.get(str(params.get("start_mode") or ""), "both")
    cam = str(params.get("cam_id") or "cam1")
    round_cfg = {"cam": "cam1" if cam == "all" else cam}
    if heat > 0:
        round_cfg["heat_sec"] = heat
    if cool > 0:
        round_cfg["cool_sec"] = cool
    loop_params = {
        "rounds": [round_cfg],
        "hardware": hardware,
        "plan_id": params.get("plan_id") or "plan_1",
    }
    if params.get("sample_interval_sec") is not None:
        loop_params["sample_interval_sec"] = params["sample_interval_sec"]
    for key in ("channel", "voltage", "current"):
        if params.get(key) is not None:
            loop_params[key] = params[key]
    return loop_params


def _timed(params):
    return _loop(_timed_loop_params(params))


def _spec(params):
    steps = list(params.get("steps") or [])
    if not steps:
        raise ValueError("spec recipes need steps")
    args = [
        f"steps={_lit(steps)}",
        f"safety={_lit(dict(params.get('safety') or {}))}",
        f"criterion={_lit(str(params.get('criterion') or 'steps_completed'))}",
        f"max_attempts={_lit(int(params.get('max_attempts') or 1))}",
        f"max_total_sec={_lit(float(params['max_total_sec']) if params.get('max_total_sec') else None)}",
        f"cam_id={_lit(str(params.get('cam_id') or 'cam2'))}",
        f"channel={_lit(str(params.get('channel') or 'CH1'))}",
        f"plan_id={_lit(params.get('plan_id'))}",
    ]
    for key in ("name", "profile_name"):
        if params.get(key):
            args.append(f"{key}={_lit(str(params[key]))}")
    for key in ("sample_sec", "environment_note", "reviewer_provider", "reviewer_model",
                "campaign_id", "candidate_id"):
        if params.get(key) is not None:
            args.append(f"{key}={_lit(params[key])}")
    return ("child = lab.run_spec(\n    " + ",\n    ".join(args) + "\n)\n"
            "outcome = child.get(\"outcome\") or {}\n"
            "lab.science(observed=outcome.get(\"metrics\") or outcome)\n")


def _steady(params):
    args = [f"cam_id={_lit(str(params.get('cam_id') or 'cam2'))}"]
    if params.get("profile_name"):
        args.append(f"profile_name={_lit(str(params['profile_name']))}")
    return ("child = lab.run_steady_state(\n    " + ",\n    ".join(args) + "\n)\n"
            "outcome = child.get(\"outcome\") or {}\n"
            "lab.science(observed=outcome.get(\"metrics\") or outcome)\n")


def _calibrate(params):
    args = [
        f"cam_id={_lit(str(params.get('cam_id') or 'cam2'))}",
        f"power_w={_lit(float(params.get('power_w') or 5))}",
        f"duration_sec={_lit(float(params.get('duration_sec') or 120))}",
        f"max_power_w={_lit(float(params.get('max_power_w') or 6))}",
        f"channel={_lit(str(params.get('channel') or 'CH1'))}",
    ]
    if params.get("profile_name"):
        args.append(f"profile_name={_lit(str(params['profile_name']))}")
    return ("run = lab.calibrate(\n    " + ",\n    ".join(args) + "\n)\n"
            "candidate = run.get(\"profile_candidate\") or {}\n"
            "lab.science(observed=candidate)\n")


def _cool(params):
    """Outputs off, then read the camera until it is at or below ``below_c``.

    Replaces the agent's ``bash sleep``: the wait is measured, can be
    stopped, and records how long cooling really took (facts only).
    """
    if not params.get("cam_id") or params.get("below_c") is None:
        raise ValueError("cool recipes need cam_id and below_c")
    below = float(params["below_c"])
    max_sec = float(params.get("max_sec") or 900)
    sample = float(params.get("sample_sec") or 15)
    if not 0 < max_sec <= 7200:
        raise ValueError("cool max_sec must be between 1 and 7200 seconds")
    if not 2 <= sample <= 120:
        raise ValueError("cool sample_sec must be between 2 and 120 seconds")
    cam = str(params["cam_id"])
    return (
        "import time\n"
        "lab.all_off()\n"
        f"cam = {_lit(cam)}\n"
        f"below = {_lit(below)}\n"
        "readings = []\n"
        "invalid = []\n"
        "started = time.monotonic()\n"
        "\n"
        "def cooled():\n"
        "    reading = lab.read(\"temperature\", cam_id=cam)\n"
        "    if not reading.get(\"valid\") or reading.get(\"value\") is None:\n"
        "        invalid.append(round(time.monotonic() - started, 1))\n"
        "        return False\n"
        "    readings.append([round(time.monotonic() - started, 1), reading[\"value\"]])\n"
        "    return reading[\"value\"] <= below\n"
        "\n"
        f"result = lab.wait_until(cooled, timeout_sec={_lit(max_sec)}, poll_sec={_lit(sample)})\n"
        "lab.science(observed={\n"
        "    \"target_c\": below,\n"
        "    \"reached_at_sec\": readings[-1][0] if result.get(\"reached\") and readings else None,\n"
        "    \"start_temp_c\": readings[0][1] if readings else None,\n"
        "    \"final_temp_c\": readings[-1][1] if readings else None,\n"
        "    \"duration_sec\": round(time.monotonic() - started, 1),\n"
        "    \"readings\": len(readings),\n"
        "    \"invalid_readings\": len(invalid),\n"
        "    \"stop_reason\": \"reached\" if result.get(\"reached\") else (\"skipped\" if result.get(\"skipped\") else \"timeout\"),\n"
        "})\n"
    )


_SHAPES = {
    "target": _target,
    "loop": _loop,
    "timed": _timed,
    "spec": _spec,
    "steady": _steady,
    "calibrate": _calibrate,
    "cool": _cool,
}


def compile_recipe(recipe):
    if not isinstance(recipe, dict):
        raise ValueError("recipe must be an object")
    shape = str(recipe.get("shape") or "").lower()
    compile_shape = _SHAPES.get(shape)
    if compile_shape is None:
        raise ValueError("recipe shape must be target, loop, timed, spec, steady, calibrate or cool")
    params = recipe.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("recipe params must be an object")
    return compile_shape(params)


_SPEC_ARGS = ("steps", "safety", "criterion", "max_attempts", "max_total_sec", "cam_id",
              "channel", "plan_id", "name", "profile_name", "sample_sec", "environment_note",
              "reviewer_provider", "reviewer_model", "campaign_id", "candidate_id")


def preflight(recipe):
    """Run a recipe's own checks before its run record exists.

    A spec's step, budget, envelope and plan checks used to run inside the
    protocol, so a typo became a Failed run in Activity.
    Raises ValueError with the same message the child run would give.
    """
    shape = str((recipe or {}).get("shape") or "").lower()
    params = (recipe or {}).get("params") or {}
    if shape in ("loop", "timed"):
        _check_loop_supply(_timed_loop_params(params) if shape == "timed" else params)
        return
    if shape != "spec":
        return
    from automation.protocol_capabilities import ProtocolCapabilityProvider
    from automation.runs import service as runs

    kwargs = {key: params[key] for key in _SPEC_ARGS if params.get(key) is not None}
    cfg = ProtocolCapabilityProvider.spec_config(**kwargs)
    cfg["request_id"] = "preflight"
    runs.propose_spec(cfg, check_only=True)


def _heats(round_cfg):
    return isinstance(round_cfg, dict) and any(
        round_cfg.get(key) is not None for key in ("heat", "heat_to", "heat_sec"))


def _check_loop_supply(params):
    """A DC loop that heats must say its supply setting.

    Without it the loop executor's default 5 V / 1 A applies: about 0.9 W on
    a 27 ohm heater, so a heat-to-50 °C round never got there.
    The default itself is unchanged; it just is not chosen
    silently any more.
    """
    hardware = str(params.get("hardware") or "vlm_only")
    if hardware not in ("dc", "both"):
        return
    if not any(_heats(item) for item in params.get("rounds") or []):
        return
    if params.get("voltage") is None or params.get("current") is None:
        raise ValueError(
            "A DC loop with a heat phase needs voltage and current (V, A). Without them the "
            "loop default 5 V / 1 A applies, about V^2/R = 0.9 W on a 27 ohm heater.")
