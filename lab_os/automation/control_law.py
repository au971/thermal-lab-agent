"""Pure control-law math shared by the controller and its tests.

No hardware, VLM or database access: these helpers only transform readings into
commands and describe hold stability.
"""

import math
import statistics

POWER_TRIP_TOLERANCE_FRAC = 0.05
# A fall larger than this between two accepted readings is treated as a
# possible OCR dip, even inside a falling run.
REAL_FALL_STEP_MAX_C = 3.0
POWER_TRIP_TOLERANCE_W = 0.5
HOLD_STABLE_BAND_C = 2.0


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _power_over_limit(power_w, limit):
    """Allow a small transient overshoot; a sustained one still stops the run."""
    return power_w > limit + max(POWER_TRIP_TOLERANCE_W, limit * POWER_TRIP_TOLERANCE_FRAC)


def _max_temp_jump(dt_sec):
    """Plausible change between reads: a fixed 5 °C was too tight for a fast ramp.

    A 33 W ramp can move >10 °C between 3 s samples; rejecting that forever
    froze the controller at its last good reading (36.35 °C) while the specimen
    actually reached 100 °C. OCR glitches (e.g. reading the 100.2 °C scale mark
    instead of the crosshair) are still much larger than this allowance.
    """
    return max(10.0, 10.0 * max(0.0, dt_sec))


def _filtered_temperature(window, samples):
    """Median of the most recent accepted raw readings, or None."""
    count = max(1, int(samples or 1))
    values = list(window)[-count:]
    return statistics.median(values) if values else None


def _control_temperature(filtered, raw, recent=None):
    """Asymmetric filter: reject downward OCR dips, accept upward movement.

    A plain median lags a real rise by 2-4 s. Letting the latest raw value pull
    the control estimate up (by at most its 0.5 °C lead) makes the loop stop
    heating sooner, while a low raw outlier cannot make it heat harder.

    ``recent`` is the window of accepted raw readings (oldest first). When its
    last three readings fall one after another, by at most
    ``REAL_FALL_STEP_MAX_C`` per step, the fall is real cooling rather than a
    single OCR dip, so the latest reading is used. The median otherwise held
    the estimate ~2 °C high for two samples after an overshoot
    (39.5 °C used while the plate read 37.8 °C).
    """
    if filtered is None:
        return float(raw)
    if recent is not None and len(recent) >= 3:
        a, b, c = (float(value) for value in list(recent)[-3:])
        if a > b > c and b - c <= REAL_FALL_STEP_MAX_C:
            return c
    return max(float(filtered), float(raw) - 0.5)


def _hold_stability(samples, target, hold_sec, final_raw, band_c=HOLD_STABLE_BAND_C):
    """Describe whether the hold stayed within a band, not just its last sample.

    `target_held` previously meant only "final raw >= target", so a run that
    overshot to +5 °C still reported held=true. This helper separates:
    - target_held_final: final raw still at/above target;
    - target_held_stable: every accepted hold sample stayed within target +/- band.
    Both are None when the run had no hold.
    """
    if hold_sec <= 0:
        return {
            "target_held": None,
            "target_held_final": None,
            "target_held_stable": None,
            "hold_band_c": None,
            "hold_sample_count": 0,
            "hold_min_temp_c": None,
            "hold_max_temp_c": None,
            "hold_max_deviation_c": None,
        }
    hold_values = [
        float(sample.get("temp_raw", sample.get("temp")))
        for sample in samples
        if sample.get("phase") == "hold"
        and sample.get("valid", True)
        and sample.get("temp_raw", sample.get("temp")) is not None
    ]
    final_ok = bool(final_raw is not None and float(final_raw) >= float(target))
    if not hold_values:
        return {
            "target_held": None,
            "target_held_final": final_ok,
            "target_held_stable": None,
            "hold_band_c": float(band_c),
            "hold_sample_count": 0,
            "hold_min_temp_c": None,
            "hold_max_temp_c": None,
            "hold_max_deviation_c": None,
        }
    max_deviation = max(abs(value - float(target)) for value in hold_values)
    stable = final_ok and max_deviation <= float(band_c)
    return {
        "target_held": stable,
        "target_held_final": final_ok,
        "target_held_stable": stable,
        "hold_band_c": float(band_c),
        "hold_sample_count": len(hold_values),
        "hold_min_temp_c": round(min(hold_values), 3),
        "hold_max_temp_c": round(max(hold_values), 3),
        "hold_max_deviation_c": round(max_deviation, 3),
    }


def _resistance_estimate(v_meas, i_meas, probe_r):
    """Best available load resistance for converting power limits to amps."""
    if v_meas > 0.5 and i_meas > 0.05:
        resistance = v_meas / i_meas
        if 0.5 <= resistance <= 200.0:
            return resistance
    if probe_r and probe_r > 0.05:
        return float(probe_r)
    return None


def _amp_rate_limit(i_cmd, i_prev):
    """Keep the coarse ±0.5 A/cycle guard, but never resurrect a zero command.

    The clamp used to raise a safety/failed-read zero back to ``i_prev-0.5``,
    which kept the PSU on after the controller had decided to cut output.
    """
    if i_cmd <= 0.02:
        return 0.0
    if i_prev is None:
        return i_cmd
    return _clamp(i_cmd, i_prev - 0.5, i_prev + 0.5)


def _limit_power_slew(i_cmd, i_prev, v_meas, i_meas, probe_r,
                      max_slew_w_per_s, dt_sec, measured_power=None):
    """Limit normal command changes to a power rate, not just an amp step.

    A 0.5 A/cycle clamp at a rising heater resistance can still swing the
    electrical power by many watts. This bound is expressed in W/s so the same
    command is smooth across resistance changes. The measured power is used as
    the starting point when available, because the supply's actual output can
    lag the previous command. A zero command is always immediate: safety/
    failed-read output cuts must never be ramped down.
    """
    try:
        slew = float(max_slew_w_per_s)
    except (TypeError, ValueError):
        return i_cmd
    if i_prev is None or i_cmd <= 0.02 or slew <= 0.0:
        return i_cmd
    step = max(0.05, slew * max(0.1, float(dt_sec or 0.0)))
    measured = None
    try:
        if measured_power is not None and math.isfinite(float(measured_power)):
            measured = max(0.0, float(measured_power))
    except (TypeError, ValueError):
        measured = None
    resistance = _resistance_estimate(v_meas, i_meas, probe_r)
    if resistance:
        p_prev = measured if measured is not None else i_prev * i_prev * resistance
        p_new = i_cmd * i_cmd * resistance
        if p_new > p_prev + step:
            return math.sqrt(max(0.0, p_prev + step) / resistance)
        if p_new < p_prev - step:
            return math.sqrt(max(0.0, p_prev - step) / resistance)
        return i_cmd
    if v_meas > 0.5:
        p_prev = measured if measured is not None else i_prev * v_meas
        p_new = i_cmd * v_meas
        if p_new > p_prev + step:
            return (p_prev + step) / v_meas
        if p_new < p_prev - step:
            return max(0.0, p_prev - step) / v_meas
    return i_cmd


def _feedforward_current(model, temp, ambient, phase, target, ramp_sec, elapsed,
                         v_last, probe_r, tuning, model_ambient=None, loss_temp=None,
                         resistance=None, catchup=True):
    """Physical feedforward plus a bounded catch-up slope.

    The unbounded (target-temp)/remaining catch-up term could command a large
    power step near the deadline. It is capped relative to the nominal ramp
    slope, which keeps the approach smooth without changing the target time.
    With ``catchup=False`` (declarative ramp steps) the slope is the nominal
    one until ``ramp_sec`` and zero after it.
    """
    slope_ff = 0.0
    if phase == "ramp" and ramp_sec > 0:
        nominal = max(0.0, (target - ambient) / ramp_sec)
        if catchup:
            remaining = max(ramp_sec - elapsed, 5.0)
            behind = max(0.0, (target - temp) / remaining)
            cap = max(nominal * tuning["catchup_slope_factor"], nominal + 0.05)
            slope_ff = min(behind, cap)
        else:
            slope_ff = nominal if elapsed < ramp_sec else 0.0
    loss_ambient = ambient if model_ambient is None else float(model_ambient)
    # Above the setpoint the plant must not receive extra loss-hold power for a
    # temperature it is not asked to maintain; cap the loss term at the setpoint.
    loss_temperature = temp if loss_temp is None else min(float(temp), float(loss_temp))
    if phase == "hold" and loss_temp is not None:
        # Holding means supplying the loss at the setpoint. Below it, the loss
        # at the measured temperature only holds the plate where it is: one
        # run got 2.5 W at 36.4 °C where 40 °C needs 3.7 W.
        loss_temperature = float(loss_temp)
    p_ff = tuning["feedforward_scale"] * (
        model["c_thermal_j_per_k"] * slope_ff
        + model["k_loss_w_per_k"] * max(0.0, loss_temperature - loss_ambient)
    )
    # A measured voltage from the previous cycle alternates when the supply
    # readback lags the current command, which makes feedforward current itself
    # alternate. Prefer the stable resistance estimate when available.
    stable_r = resistance if (resistance and resistance > 0.05) else (
        probe_r if (probe_r and probe_r > 0.05) else None
    )
    if stable_r:
        i_ff = math.sqrt(max(p_ff, 0.0) / stable_r)
    elif v_last > 1.0:
        i_ff = p_ff / v_last
    else:
        i_ff = p_ff / 10.0
    return i_ff, p_ff, slope_ff


def _recent_trend(samples, window=4):
    """Filtered temperature slope from the most recent valid samples (C/s)."""
    recent = []
    for row in reversed(samples or []):
        try:
            temperature = float(row.get("temp_raw", row.get("temp")))
            elapsed = float(row.get("elapsed"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(temperature) or not math.isfinite(elapsed):
            continue
        recent.append((elapsed, temperature))
        if len(recent) >= window:
            break
    if len(recent) < 2:
        return 0.0
    recent.reverse()
    span = recent[-1][0] - recent[0][0]
    if span <= 0:
        return 0.0
    return (recent[-1][1] - recent[0][1]) / span


def _apply_overshoot_guard(i_cmd, temp_control, temp_raw, threshold, trend, tuning):
    """Bleed current above the setpoint, but not while the specimen is falling."""
    overshoot = max(float(temp_control), float(temp_raw)) - float(threshold)
    if overshoot <= 0:
        return i_cmd
    bleed = min(0.40, tuning["overshoot_bleed_a_per_c"] * overshoot)
    # If the temperature is already falling, a full bleed over-corrects and
    # creates a cold undershoot followed by another overshoot.
    if trend < -0.01:
        bleed *= 0.25
    return max(0.0, i_cmd - bleed)


def _update_integral(i_trim, error, dt_sec, tuning, saturated=False):
    """Conditional PI integration with deadband and anti-windup."""
    deadband = tuning["deadband_c"]
    if abs(error) <= deadband:
        return i_trim
    step = tuning["ki_a_per_c_s"] * max(0.1, float(dt_sec or 0.0)) * error
    if i_trim * error < 0:
        # Unwind faster when the error reverses, so a stale trim cannot keep
        # heating after the specimen has crossed the setpoint.
        step *= 2.0
    if saturated:
        # Freeze integration in the saturated direction even when the current
        # trim is still zero; allow it only when it would unwind the trim.
        if (error > 0 and i_trim >= 0) or (error < 0 and i_trim <= 0):
            step = 0.0
    limit = tuning["integral_limit_a"]
    return _clamp(i_trim + step, -limit, limit)

