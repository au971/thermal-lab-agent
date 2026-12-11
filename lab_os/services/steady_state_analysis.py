"""Check a temperature hold for evidence of steady-state electrical heat input."""

from math import isfinite
from statistics import fmean


WINDOW_SEC = 120
MIN_COVERAGE_SEC = 105
MIN_SAMPLES = 15
MAX_GAP_SEC = 12
MIN_VALID_FRACTION = 0.90
MAX_TARGET_ERROR_C = 0.5
MAX_DRIFT_C_PER_MIN = 0.25
MAX_MEAN_TEMP_CHANGE_C = 0.4
MAX_POWER_CHANGE_W = 0.25
MIN_POWER_W = 0.05
MIN_BASELINE_DIFFERENCE_C = 3.0

STEADY_STATE_CRITERIA = {
    "measurement_windows": "Last two adjacent 120 s windows of the hold",
    "coverage_per_window": "At least 105 s, 15 samples and 90% valid readings",
    "maximum_sample_gap": "12 s between valid readings, including the end of the hold",
    "maximum_mean_target_error": "0.50 °C per window",
    "maximum_temperature_drift": "0.25 °C/min per window",
    "maximum_change_in_mean_temperature": "0.40 °C between windows",
    "maximum_change_in_mean_power": "0.25 W between windows",
    "minimum_mean_heater_power": "0.05 W per window",
    "baseline_for_coefficient": "Stable unpowered baseline at least 3 °C below the hold",
}


def _window(rows, start, end):
    valid = [row for row in rows if row.get("valid", True) and all(
        isfinite(row[key]) for key in ("elapsed_sec", "temp_c", "power_w")
    )]
    if len(valid) < MIN_SAMPLES or len(valid) / len(rows) < MIN_VALID_FRACTION:
        return None
    times = [row["elapsed_sec"] for row in valid]
    durations = [right - left for left, right in zip(times, times[1:])]
    coverage = times[-1] - times[0]
    if (coverage < MIN_COVERAGE_SEC or min(durations) <= 0
            or max(times[0] - start, end - times[-1], *durations) > MAX_GAP_SEC):
        return None

    def time_mean(values):
        return sum(dt * (a + b) / 2 for dt, a, b in zip(durations, values, values[1:])) / coverage

    temperatures = [row["temp_c"] for row in valid]
    powers = [row["power_w"] for row in valid]
    mean_time = fmean(times)
    centered_time = [time - mean_time for time in times]
    mean_temp = fmean(temperatures)
    slope = sum(t * (v - mean_temp) for t, v in zip(centered_time, temperatures))
    slope /= sum(t * t for t in centered_time)
    return {"mean_temp_c": time_mean(temperatures), "mean_power_w": time_mean(powers),
            "drift_c_per_min": slope * 60, "coverage_sec": coverage, "valid_samples": len(valid),
            "first_sample_sec": times[0], "last_sample_sec": times[-1]}


def evaluate_steady_state(samples, target_c, ambient_c):
    result = {"steady": False, "mean_temp_c": None, "mean_power_w": None,
              "loss_w_per_k": None, "criteria": STEADY_STATE_CRITERIA, "metrics": {}}
    hold = [row for row in samples if row["phase"] in ("hold_temp", "hold")]
    if not hold or not isfinite(hold[-1]["elapsed_sec"]):
        return {**result, "reason": "No usable hold data were recorded."}

    end = hold[-1]["elapsed_sec"]
    split = end - WINDOW_SEC
    start = split - WINDOW_SEC
    previous = _window([row for row in hold if start <= row["elapsed_sec"] <= split], start, split)
    recent = _window([row for row in hold if split < row["elapsed_sec"] <= end], split, end)
    if previous is None or recent is None:
        return {**result, "reason": "Insufficient valid hold samples in the last two windows."}
    if recent["first_sample_sec"] - previous["last_sample_sec"] > MAX_GAP_SEC:
        return {**result, "reason": "A gap between the hold windows prevents a steady-state estimate."}

    result["metrics"] = {
        f"{label}_{key}": round(value, 4)
        for label, window in (("previous", previous), ("recent", recent))
        for key, value in window.items()
    }
    power_change = abs(previous["mean_power_w"] - recent["mean_power_w"])
    mean_temp_change = abs(previous["mean_temp_c"] - recent["mean_temp_c"])
    result["metrics"]["mean_power_change_w"] = round(power_change, 4)
    result["metrics"]["mean_temp_change_c"] = round(mean_temp_change, 4)
    windows = (previous, recent)
    if any(abs(window["mean_temp_c"] - target_c) > MAX_TARGET_ERROR_C for window in windows):
        return {**result, "reason": "The mean hold temperature was outside the target tolerance."}
    if any(abs(window["drift_c_per_min"]) > MAX_DRIFT_C_PER_MIN for window in windows):
        return {**result, "reason": "Temperature was still drifting above the steady-state limit."}
    if mean_temp_change > MAX_MEAN_TEMP_CHANGE_C:
        return {**result, "reason": "Mean temperature did not settle between the two windows."}
    if power_change > MAX_POWER_CHANGE_W:
        return {**result, "reason": "Mean heater power did not settle between the two windows."}
    if any(window["mean_power_w"] < MIN_POWER_W for window in windows):
        return {**result, "reason": "The holding windows did not show sufficient heater input."}

    mean_temp = fmean(window["mean_temp_c"] for window in windows)
    mean_power = fmean(window["mean_power_w"] for window in windows)
    coefficient = None
    if ambient_c is not None and isfinite(ambient_c) and mean_temp - ambient_c >= MIN_BASELINE_DIFFERENCE_C:
        coefficient = round(mean_power / (mean_temp - ambient_c), 4)
    return {**result, "steady": True, "mean_temp_c": round(mean_temp, 3),
            "mean_power_w": round(mean_power, 4), "loss_w_per_k": coefficient,
            "reason": "The last two hold windows met the temperature and mean-power stability criteria."}
