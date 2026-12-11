---
name: temperature-control
description: Reference manual for adaptive closed-loop temperature control (tool_run target_c) — how the controller identifies the specimen, profile lifecycle, power estimates, safety limits, supervision flags, result fields, the finalize gate and known failure modes.
---

# Adaptive temperature control — reference

A target run (`tool_run` with `target_c` + `max_power_w`, optional `ramp_sec`, `hold_sec`,
`cool_sec`, `sample_sec`, `cam_id`, `profile_name`, `environment_note`) heats the specimen to a
temperature by adjusting DC current from fresh camera readings. Fixed-power heat/cool
recipes are the `rounds` and `steps` shapes; they do not adapt current.

## How the controller works

- On start it runs a 2 s low-power probe to measure the heater's cold resistance `R`, then
  looks `R` up among the **active** thermal profiles. A match can warm-start the model;
  otherwise the specimen is new and C (heat capacity) and k (loss coefficient) are learned
  live during the ramp. A pre-saved profile and `preset='calibrate'` are optional.
- The control law is fixed (smooth, 2 s tick). Your levers are target / ramp / hold / cool,
  `max_power_w`, the active `profile_name` and the chart `sample_sec`.
- Every cycle reads a fresh temperature from the Lab OS VLM read API. The Lab OS monitor
  records independently on the `sample_sec` grid (plan CSV, chart, snapshots of all active
  cameras), so the control log and the chart can differ slightly.
- Raw accepted readings drive the safety checks; a median of recent readings drives the
  control error (internal detail). Power changes are rate-limited; safety cuts are immediate.
- The controller enables the camera stream itself. It refuses to start when the specimen is
  already at or above the target.
- The supply may be in CC or CV mode; the power status reports which.

## Profiles

- `tool_list_thermal_profiles` lists active valid profiles: C, k, tau, R², cold resistance,
  `max_steady_c_at_power`, trusted flag. Active profiles are current best models, not an
  archive; invalid ones are deleted.
- When several active profiles match the cold resistance, `profile_name` must be explicit;
  the backend refuses ambiguous auto-selection and never substitutes another profile.
- A run returns a `profile_candidate` (in `tool_runs(action="control_result")`). It stays
  inactive until `tool_update_thermal_profile` promotes it:
  - `replace` — better model for the same setup (replaces the active entry);
  - `keep_variant` — a genuinely different setup; needs a new name and reason;
  - `discard` — not worth keeping.
- `fit_valid=false` or `reliable=false` (weak fit, temperature drop under power, high
  tracking error) is not promotable. A run with a declared disturbance (`environment_note`,
  e.g. a fan) is normally not a clean profile.
- Profiles describe past setups. If the live response contradicts the selected profile,
  the specimen, supply, insulation or camera may have changed.

## Estimates from a profile

Planning only; these are not sent to the controller.

- steady hold power ≈ k × (target − ambient)
- ramp peak power ≈ C × ΔT / ramp_sec + k × (target − ambient)
- compare `max_power_w` with the profile's `max_steady_c_at_power` and keep margin to 100 °C.

A cap that is too low plateaus short of the target and the run is reported incomplete.
`tool_runs(action="control_history")` lists recent runs for comparison.

## Safety envelope

- Max temperature 100 °C; the target must be at least 1 °C below it.
- Current/voltage limits come from the active DC supply (MP711057: 10 A / 30 V;
  SPD3303C: 3.2 A / 30 V); the backend applies them.
- The thermal imager saturates at 130 °C; 129-130 °C means over-temperature.
- Stops come only from sensor/hardware checks: 100/129 °C, failed, flat, frozen or jumping
  readings, overshoot, power limits, lost DC supply. Model divergence (`model_warning`,
  `model_divergence_max_c`) is advisory and never stops a run.

## Supervision

`tool_runs(action="control_supervision")` returns flags and reasons:

| Flag | Meaning |
|---|---|
| `tracking_error_high` | measured temperature far from the ramp reference |
| `power_cap_saturated` | power at ≥95% of the cap for several samples |
| `temp_falling_while_heating` | temperature dropping under power |
| `ocr_invalid` | temperature readout failing |
| `error_worsening` | tracking error growing |

It also reports `eta_sec`. `tool_runs(action="wait")` returns an interim supervision
snapshot about every 25 s while the run continues. `tool_runs(action="control_record")`
stores a decision (`continue`, `watch`, `stop`, `replan`, `discard_profile`, ...) with its
reason in the run audit.

## Result fields

From `tool_runs(action="control_result")`:

- `target_reached_any` — crossed the target at least once;
- `target_reached_final` — final accepted raw sample at/above target;
- `target_held_final` — with a hold, final sample still at/above target;
- `target_held` / `target_held_stable` — every accepted hold sample within `hold_band_c`
  (default ±2 °C) and final at/above target; overshoot or a mid-hold dip makes it false;
- `hold_min_temp_c` / `hold_max_temp_c` / `hold_max_deviation_c`;
- `peak_temp_c` / `overshoot_c` / `time_at_or_above_target_sec` / `peak_power_w`;
- `closest_to_target_temp_c` with `closest_to_target_elapsed_sec` / `closest_to_target_delta_c`;
- `feedforward_initial_profile` → `feedforward_profile` (differ when the model changed mid-run);
- durations: `total_duration_sec` = `setup_sec` + `control_total_sec` (already includes the
  time after the last control sample, `control_elapsed_sec`) + cooling + `finalization_sec`;
- voltage: `voltage_set_v` / `start_voltage_set_v` / `final_voltage_set_v` are the
  ceiling/setpoint; the loop controls current, so the measured terminal voltage is
  `first_energized_voltage_v`, `final_voltage_measured_v`, `max_voltage_measured_v`;
- `monitor_error` — the chart/snapshots were not recorded.

`target_reached` is strict; a run that ends near target (e.g. 79.5 vs 80 °C) can still be
reported as basically reached with the actual values, and its candidate can be promoted.

## Finalize gate

Before finalization `control_result` returns a "RUN NOT FINALIZED" notice. The backend
`control_finalize` returns `blocked` with `action_required` until:

- the profile candidate has an explicit decision (promoted, kept or discarded), and
- a missed, transient or unstable target has a `tool_runs(action="control_diagnose")`
  record.

Only `status=finalized` carries the finalized report (`report`), including the chart's
last sample.

## Report conventions

The finalized report has four items: what was done (camera, target/ramp/hold/cool, power
budget, profile and feedforward), two temperatures (the control log's closest-to-target
value and the chart's last sample, never averaged), the experiment duration with its
breakdown, and the start/final measured voltage next to the setpoint. In user-facing text
the control log is "后台" and the chart is "图表".

## Known failures

- Camera warming up: the backend waits up to 20 s for a fresh frame; "no readable
  temperature yet ... retry in a few seconds" usually clears on one retry after ~5 s.
- "no temperature readout visible in the image": the instrument screen shows no number
  (measurement display off, camera moved, screen asleep); retrying does not help until the
  readout is restored.
- No frame or failing readings stop the run; the stop reason names it.
