"""Platform-side evidence helpers (statistics live in lab_sdk.evidence)."""

import json
from pathlib import Path

CALIBRATION_PATH = Path("agent_workspace") / "uncertainty.json"


def _calibrated_base():
    try:
        data = json.loads(CALIBRATION_PATH.read_text(encoding="utf-8"))
        value = float(data.get("temperature_c"))
    except Exception:
        return 0.3, "OCR baseline 0.3 °C"
    if value <= 0 or value > 10:
        return 0.3, "OCR baseline 0.3 °C"
    return value, f"calibrated baseline {value:.2f} °C"


def uncertainty_from_result(result):
    """Heuristic temperature uncertainty from a controller run.

    This is deliberately transparent: a baseline (default OCR 0.3 °C, or the
    calibrated value in agent_workspace/uncertainty.json) plus observed
    tracking error plus a model-fit penalty. It is an estimate, not a
    calibrated measurement uncertainty.
    """
    result = result or {}
    sigma, basis_label = _calibrated_base()
    basis = [basis_label]
    try:
        error = float(result.get("max_error") or result.get("hold_max_deviation_c") or 0)
    except (TypeError, ValueError):
        error = 0.0
    if error > 0:
        penalty = min(1.0, 0.1 * error)
        sigma += penalty
        basis.append(f"tracking error penalty {penalty:.2f} °C")
    candidate = result.get("profile_candidate") or {}
    try:
        r2 = float(candidate.get("fit_r2"))
    except (TypeError, ValueError):
        r2 = None
    if r2 is not None and r2 < 0.98:
        penalty = min(1.0, (0.98 - r2) * 2.0)
        sigma += penalty
        basis.append(f"model fit penalty {penalty:.2f} °C")
    if candidate.get("reliable") is False:
        sigma += 0.3
        basis.append("unreliable profile +0.3 °C")
    if result.get("target_held") is False:
        sigma += 0.3
        basis.append("hold not stable +0.3 °C")
    return {"final_temp_c": round(sigma, 2), "basis": basis}
