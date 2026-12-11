"""One control tick, shared by every closed-loop experiment.

The step engine (``automation.control.engine``) runs target-temperature runs
and declarative specs through the same pieces, so a fix to reading, safety or
command shaping lands once:

* ``TemperatureReader``: one fresh VLM read, failed-read and jump handling,
  and the median window that feeds the control temperature.
* ``SafetyMonitor``: every stop condition that uses raw readings or the
  supply readback (sensor saturation, over-temperature, lost sensor, frozen
  reading, supply disconnected or not delivering, sustained overshoot).
* ``ModelShadow``: advisory model-vs-reading divergence (never stops a run).
* ``temperature_command`` and ``bound_command``: feedforward + PI with the
  overshoot guard, then the rate, current and power limits.

Pure control math stays in ``automation.control_law``.
"""

from __future__ import annotations

import math

from automation.control import runtime as rt

OVERSHOOT_STOP_C = 5.0          # raw above target + this, twice in a row, stops
OVERSHOOT_STOP_COUNT = 2
FROZEN_COUNT = 3                # flat readings under power before a stop
PSU_LOST_COUNT = 3              # commanded current without output before a stop
SENSOR_SATURATION_C = 129.0


class TemperatureReader:
    """Fresh reading + validity; the window holds accepted raw readings."""

    def __init__(self, video_manager, cam_id, ambient, filter_samples):
        self.video_manager = video_manager
        self.cam_id = cam_id
        self.filter_samples = filter_samples
        self.window: list[float] = []
        self.last_good = float(ambient)
        self.last_good_elapsed = 0.0
        self.failed_reads = 0

    def read(self, elapsed):
        """Return ``(temp, temp_raw, temp_control, valid)``.

        A failed read or an implausible jump keeps the last accepted value as
        ``temp_raw`` and marks the sample invalid; the engine cuts output on a
        failed read. Readings at or above the limit stay valid so the safety
        check stops on them.
        """
        raw = rt._read_temp(self.video_manager, self.cam_id, samples=1, width=960)
        valid = raw is not None
        if raw is None:
            self.failed_reads += 1
            print(f"[TempControl] temperature read failed ({self.failed_reads}/3)")
            raw = self.last_good
        else:
            self.failed_reads = 0
            # Reject implausible jumps, scaled with the time since the last
            # accepted reading (a fixed 5 °C threshold once froze the loop at
            # 36 °C while the specimen reached 100 °C).
            if abs(raw - self.last_good) > rt._max_temp_jump(elapsed - self.last_good_elapsed):
                raw = self.last_good
                valid = False
            else:
                self.last_good = float(raw)
                self.last_good_elapsed = elapsed
                self.window.append(float(raw))
                if len(self.window) > 9:
                    del self.window[:-9]
        temp = rt._filtered_temperature(self.window, self.filter_samples)
        if temp is None:
            temp = float(raw)
        temp_control = rt._control_temperature(temp, raw, self.window)
        return float(temp), float(raw), float(temp_control), valid


class SafetyMonitor:
    """Stop conditions checked every tick, before a command is computed."""

    def __init__(self, max_temp):
        self.max_temp = float(max_temp)
        self.prev_reading = None
        self.flat_count = 0
        self.psu_lost_count = 0
        self.overshoot_count = 0

    def check(self, *, temp_raw, failed_reads, i_prev, v_meas, i_meas, power_w,
              error=None, target=None):
        """Return a stop reason, or None to continue."""
        return (self.check_supply(i_prev=i_prev, v_meas=v_meas, i_meas=i_meas)
                or self.check_readings(temp_raw=temp_raw, failed_reads=failed_reads,
                                       power_w=power_w, error=error, target=target))

    def check_supply(self, *, i_prev, v_meas, i_meas):
        """Supply disconnected, or commanded current without output."""
        try:
            connected = rt.power_ctrl.is_connected()
        except Exception:  # noqa: BLE001 - an unknown state is not a disconnect
            connected = True
        if not connected:
            return "DC supply disconnected; check PSU connection"
        if (i_prev or 0.0) > 0.02 and v_meas < 0.5 and i_meas < 0.02:
            self.psu_lost_count += 1
        else:
            self.psu_lost_count = 0
        if self.psu_lost_count >= PSU_LOST_COUNT:
            return "DC supply not delivering power; check PSU output/connection"
        return None

    def check_readings(self, *, temp_raw, failed_reads, power_w, error=None, target=None):
        """Frozen reading, saturation, over-temperature, lost sensor, overshoot."""
        # A reading that stays flat while meaningful power is applied far from
        # the setpoint is a frozen display; a model fitted from the same frozen
        # samples would agree with it and hide the fault.
        if (error is not None and self.prev_reading is not None
                and abs(temp_raw - self.prev_reading) < 0.3
                and power_w > 2.0 and abs(error) > 5.0):
            self.flat_count += 1
        else:
            self.flat_count = 0
        self.prev_reading = temp_raw
        if self.flat_count >= FROZEN_COUNT:
            return f"temperature reading frozen at {temp_raw:.1f} °C while heating"

        if temp_raw >= SENSOR_SATURATION_C:
            return f"sensor saturated at {temp_raw:.1f} °C (>=129 °C)"
        if temp_raw >= self.max_temp:
            return f"over-temperature {temp_raw:.1f} °C"
        if failed_reads >= 3:
            return "temperature sensor lost"
        if target is not None and temp_raw > target + OVERSHOOT_STOP_C:
            self.overshoot_count += 1
            if self.overshoot_count >= OVERSHOOT_STOP_COUNT:
                return f"overshoot: {temp_raw:.1f} °C exceeds target+5 °C"
        else:
            self.overshoot_count = 0
        return None


class ModelShadow:
    """Integrate the feedforward model alongside the readings (advisory only)."""

    def __init__(self, ambient, max_temp):
        self.ambient = float(ambient)
        self.max_temp = float(max_temp)
        self.value = None
        self.t = None
        self.max_divergence = 0.0
        self.at = None
        self.reading = None
        self.estimate = None
        self._warned = False
        self._high_warned = False

    def update(self, model, elapsed, power_w, temp_control):
        if not model:
            return
        if self.value is None:
            self.value = self.ambient
            self.t = elapsed
        dt = max(0.0, elapsed - self.t)
        self.t = elapsed
        self.value += dt * (
            power_w - model["k_loss_w_per_k"] * (self.value - self.ambient)
        ) / model["c_thermal_j_per_k"]
        divergence = abs(temp_control - self.value)
        if divergence > self.max_divergence:
            self.max_divergence = divergence
            self.at = elapsed
            self.reading = temp_control
            self.estimate = self.value
        if divergence <= 15.0:
            # Trust a consistent reading enough to correct model drift.
            self.value = 0.8 * self.value + 0.2 * temp_control
        elif not self._warned:
            self._warned = True
            print(
                f"[TempControl] model divergence (advisory only): reading "
                f"{temp_control:.1f} °C vs model estimate {self.value:.1f} °C "
                f"(C={model['c_thermal_j_per_k']:.1f} J/K, R2={model.get('r2')})"
            )
        if self.value >= self.max_temp - 3.0 and not self._high_warned:
            self._high_warned = True
            print(
                f"[TempControl] model shadow {self.value:.1f} °C is near the "
                f"temperature limit; advisory only, sensor checks remain active"
            )

    def summary(self):
        return {
            "model_divergence_max_c": round(self.max_divergence, 2) if self.max_divergence else 0.0,
            "model_divergence_at_sec": round(self.at, 2) if self.at is not None else None,
            "model_divergence_reading_c": self.reading,
            "model_divergence_estimate_c": self.estimate,
            "model_shadow_final_c": round(self.value, 2) if self.value is not None else None,
            "model_warning": (
                f"model/reading divergence reached {self.max_divergence:.1f} °C at "
                f"{self.at:.1f}s (advisory only; not used to stop the run)"
                if self.max_divergence > 15.0 else None
            ),
        }


def live_model(samples, ambient, reference):
    """A live C/k fit when it is good and consistent with the warm model."""
    live = rt._estimate_live_model(samples, ambient)
    if (live and live[0] is not None and live[1] is not None and live[2] is not None
            and live[2] >= 0.75
            and rt._feedforward_live_consistent(live[0], live[1], reference, live[2])):
        return {"name": "live", "c_thermal_j_per_k": live[0],
                "k_loss_w_per_k": live[1], "r2": live[2]}
    return None


def temperature_command(*, model, tuning, phase, temp_set, temp_control, temp_raw,
                        ramp_start_c, ramp_target_c, ramp_sec, ramp_elapsed,
                        catchup, loss_ambient, probe_r, v_last, max_current,
                        i_trim, i_base, cycle_dt, guard_threshold, trend):
    """Feedforward + PI (or model-free steps), then the overshoot guard.

    ``phase`` is "ramp" or "hold". Returns ``(i_cmd, i_trim)``.
    """
    error = temp_set - temp_control
    deadband = tuning["deadband_c"]
    error_eff = 0.0 if abs(error) <= deadband else error
    if model:
        i_ff, _p_ff, _slope = rt._feedforward_current(
            model, temp_control, ramp_start_c, phase, ramp_target_c, ramp_sec,
            ramp_elapsed, v_last, probe_r, tuning, model_ambient=loss_ambient,
            loss_temp=temp_set, resistance=probe_r, catchup=catchup,
        )
        tentative = i_ff + tuning["kp_a_per_c"] * error_eff + i_trim
        saturated = (
            (tentative >= max_current and error_eff > 0)
            or (tentative <= 0 and error_eff < 0)
            # Do not integrate more current while the raw reading is already
            # at/above the setpoint, even if the median lags.
            or (error_eff > 0 and temp_raw >= temp_set - 0.5)
        )
        i_trim = rt._update_integral(i_trim, error, cycle_dt, tuning, saturated)
        # Active unwind: the raw reading proves the specimen is above the
        # setpoint, so a positive integral must not keep heating.
        if temp_raw > temp_set + 0.5 and i_trim > 0:
            i_trim = max(0.0, i_trim - max(0.02, 0.01 * (temp_raw - temp_set - 0.5) * cycle_dt))
        i_cmd = i_ff + tuning["kp_a_per_c"] * error_eff + i_trim
    else:
        # Until C/k are known, move in small strategy-dependent steps.
        step = tuning["no_model_step_a"]
        i_cmd = i_base
        if error_eff > 2.0:
            i_cmd += step
        elif error_eff > deadband:
            i_cmd += step * 0.5
        elif error_eff < -2.0:
            i_cmd -= step * 1.2
        elif error_eff < -deadband:
            i_cmd -= step * 0.5
    # Overshoot protection: bleed current above the guard threshold, softened
    # when the specimen is already falling.
    i_cmd = rt._apply_overshoot_guard(i_cmd, temp_control, temp_raw, guard_threshold, trend, tuning)
    return i_cmd, i_trim


def bound_command(i_cmd, i_prev, *, max_current, max_power, v_meas, i_meas, power_w,
                  probe_r, tuning, cycle_dt):
    """Rate, current and power limits. A zero command always stays zero."""
    i_cmd = rt._amp_rate_limit(i_cmd, i_prev)
    i_cmd = rt._clamp(i_cmd, 0.0, max_current)
    # Hard power cap from the last measured voltage, and from the measured
    # resistance (voltage-independent; the V-based cap overshot by ~30%).
    if v_meas > 0.5:
        i_cmd = min(i_cmd, max_power / v_meas)
        if i_meas > 0.05:
            r_est = v_meas / i_meas
            if r_est > 0.5:
                i_cmd = min(i_cmd, math.sqrt(max_power / r_est))
    elif probe_r and probe_r > 0.05:
        # No voltage yet: bound the current from the probed resistance.
        i_cmd = min(i_cmd, math.sqrt(max_power / probe_r))
    return rt._limit_power_slew(
        i_cmd, i_prev, v_meas, i_meas, probe_r,
        tuning["max_power_slew_w_per_s"], cycle_dt, power_w,
    )
