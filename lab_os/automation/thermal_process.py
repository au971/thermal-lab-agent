"""Built-in thermal laser-heating process.

This is the original experiment shape: a PSU-driven heater on a specimen, a camera
and VLM readout, and a controller that ramps to a target and optionally holds.
The compile/feasibility/metrics bodies live here so the campaign queue only
talks to the ``ProcessTemplate`` interface.
"""
from __future__ import annotations

import csv
import statistics

from automation import campaign_compiler, feasibility
from automation.processes import ProcessTemplate


def _read_rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def hold_metrics(rows, steps):
    """Hold stability metrics from accepted samples, keyed by step index."""
    holds = {
        index: float(step["target_c"])
        for index, step in enumerate(steps, 1)
        if step.get("type") == "hold_temp" and step.get("target_c") is not None
    }
    if not holds:
        return {}
    by_hold = {}
    for row in rows:
        try:
            step_index = int(row.get("step_index") or 0)
            temperature = float(row.get("temp_c"))
        except (TypeError, ValueError):
            continue
        if row.get("valid_temperature") != "1" or step_index not in holds:
            continue
        by_hold.setdefault(step_index, []).append(temperature)
    if not by_hold:
        return {}
    deviations = []
    standard_deviations = []
    for step_index, temperatures in by_hold.items():
        target = holds[step_index]
        deviations.extend(abs(value - target) for value in temperatures)
        standard_deviations.append(
            statistics.pstdev(temperatures) if len(temperatures) > 1 else 0.0
        )
    worst_std = max(standard_deviations)
    return {
        "hold_max_deviation_c": max(deviations),
        "hold_mean_deviation_c": sum(deviations) / len(deviations),
        "hold_std_c": worst_std,
        "hold_temp_std_c": worst_std,
        "hold_stability": -worst_std,
        "hold_stability_score": -worst_std,
        "max_error_c": max(deviations),
        "hold_sample_count": float(len(deviations)),
    }


class ThermalProcess(ProcessTemplate):
    def compile(self, manifest, campaign, candidate) -> dict:
        return campaign_compiler.compile_experiment(
            {**campaign, "manifest": manifest}, candidate
        )

    def feasibility(self, manifest, candidate):
        return feasibility.check(manifest, candidate)

    def extract_metrics(self, run_state, run_service=None) -> dict:
        try:
            if run_service is None:
                from automation.runs import service as experiment_runs  # noqa: PLC0415
                run_service = experiment_runs
            plan = run_state.get("plan") or {}
            steps = (plan.get("spec") or {}).get("steps") or []
            path = run_service.get_samples_path(
                run_state["run_id"], run_state.get("batch_id")
            )
            return hold_metrics(_read_rows(path), steps)
        except Exception:  # noqa: BLE001 - hold metrics are optional evidence
            return {}


THERMAL_PROCESS = ThermalProcess(
    kind="thermal_spec",
    title="Thermal ramp/hold",
    description=(
        "PSU-driven heater with camera/VLM temperature readout. Candidates set "
        "target temperature and power; the deterministic controller executes the "
        "ramp and hold."
    ),
    metric_names=(
        "final_temp_c", "max_temp_c", "min_temp_c", "mean_power_w",
        "peak_power_w", "hold_max_deviation_c", "hold_std_c", "hold_stability",
    ),
)
