---
name: experiment
description: Reference manual for experiment runs — tool_run shapes, start modes, the multi-round loop's round/plan fields and examples, and run control with tool_runs.
---

# Experiment runs — reference

## tool_run shapes

Every shape is one recorded protocol run and returns a `run_id`:

- timed single round: `heat_duration_sec` / `cool_duration_sec` (+ plan_id, cam_id,
  start_mode, sample_interval_sec); runs as a one-round loop;
- multi-round loop: `rounds=[...]` (+ hardware, plan_id, plan-level fields below);
- adaptive temperature target: `target_c` + `max_power_w` (see temperature-control);
- declarative steps: `steps=[...]` (+ safety, criterion, plan_id);
- presets: `preset="steady_state"` (tested 40 °C recipe), `preset="calibrate"`;
- saved skill: `skill=...` with optional overrides;
- Python protocol: `source=...` using the `lab` object.

Actuating runs show an approval card. `auto_approve=false` records the run as awaiting
approval for the Experiments panel instead.

Run control: `tool_runs` with `get` (detail="diagnose" for evidence), `list`, `wait`,
`stop`, `pause` / `resume` / `skip` / `continue` / `modify`, `annotate`, `withdraw`.

Plan defaults: `tool_plan(action="defaults")` returns the heat/cool/sample values a plan
remembers. Value priority is: the user's explicit value > plan default > global default.

## Start modes (start_mode)

- "Start with DC": DC power supply heating only.
- "Start with Laser": the laser selected in the Laser tab. Lab OS switches the 808 nm laser
  on itself. For the Jasper X0, emission must already be ON in the Fluence GUI and the
  shutter must be opened with beam-path confirmation (`tool_set_laser_shutter`,
  `confirm=true`); `tool_read_laser_status` reports emission and shutter state.
- "Start with Both": power + the selected laser.
- "Start VLM Only": VLM temperature measurement only, no hardware.

The loop's `hardware=laser/both` uses the 808 nm laser; the Jasper X0 is not used by the
loop. `tool_read_power_status` / `tool_read_laser_status` show whether a device is
connected and how its channel/voltage/current are set.

## Loop: hardware field

- `dc`, `laser`, `both`: rounds have heat/cool stages; channel/voltage/current apply.
- `vlm_only`: no hardware, only start/stop conditions (video temperature extraction).
  "VLM heat X cool Y" is still written as `heat_sec=X, cool_sec=Y`: the backend samples
  for X+Y seconds without touching hardware and the chart shows the split.

## Loop: round fields (flat on each round object)

- `cam`: temperature camera (default cam1; may differ per round).
- `heat_sec` / `cool_sec`: heat/cool duration in seconds.
- `heat_to` / `cool_to`: heat/cool to a temperature, with `heat_max_sec` / `cool_max_sec`
  as fallback.
- `start_below` / `start_above`: start this round when the temperature drops below / rises
  above a value. `rest_sec`: rest after the previous round. `start_at`: scheduled start as
  an "HH:MM" or "HH:MM:SS" string in local backend time. Start conditions go on the round
  that waits; round 1 starts immediately unless it has one.
- `stop_sec`: vlm-only sampling duration. `stop_below` / `stop_above`: temperature-triggered
  stop for vlm-only rounds (with heat/cool, waiting for a temperature uses `start_*`).
- `anomaly_below`: a temperature below this during cooling is an anomaly; the loop pauses
  in `awaiting_operator` until `tool_runs(action="continue")` or `stop`.

"N rounds" is N round objects, or one round plus `num_rounds: N`.

## Loop: plan-level fields (next to rounds)

- `sample_interval_sec`: how often data is recorded during heat/cool/sample.
- `probe_interval_sec`: how often temperature is read while waiting for a trigger
  (REST / start_below / start_above). 0 = continuous (one VLM call, ~0.4 s); 1-2 s saves
  compute during long waits. It is not the sampling interval.
- `channel` / `voltage` / `current`.
- `end_at`: stop the whole loop at a scheduled "HH:MM[:SS]" time.

## Loop examples

VLM only, 20 s per round, cam2:

    {"rounds":[{"cam":"cam2","stop_sec":20}],"sample_interval_sec":2,"probe_interval_sec":0}

DC heat 60 s / cool 60 s, round 2 starts when the specimen drops to 28 °C:

    {"rounds":[{"cam":"cam1","heat_sec":60,"cool_sec":60},{"cam":"cam1","heat_sec":60,"cool_sec":60,"start_below":28}],"sample_interval_sec":2,"probe_interval_sec":0}

Round 1 at 13:03, round 2 after it, whole loop ends at 14:00:

    {"rounds":[{"cam":"cam2","heat_sec":4,"cool_sec":4,"start_at":"13:03"},{"cam":"cam2","heat_sec":6,"cool_sec":4}],"sample_interval_sec":2,"end_at":"14:00"}
