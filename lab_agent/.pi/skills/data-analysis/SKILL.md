---
name: data-analysis
description: Reference for analyzing experiment data CSVs (temperature curves, voltage/current) — file layout, column format, the chart template and how scripts run.
---

# Experiment data analysis

## Data location and format

Experiment data CSVs are at `collected_data/<plan name>/<batch timestamp>/<timestamp>.csv`. Batch timestamps look like `20260814_153659`.

The CSV has 14 columns (the first 6 header columns are fixed, the middle 6 are custom temperature channel names):

```
Time, Elapsed, Start Mode, Heat, Cool, Sample(s), <temperature channel 1..6>, Voltage (V), Current (A)
```

- Column 0 `Time`: absolute time `HH:MM:SS`
- Column 1 `Elapsed`: relative seconds, formatted like `"1 m 30 s"` (needs parsing into seconds)
- Columns 6~11: 6 temperature channels (column names are user-defined labels)
- Column 12: voltage V; column 13: current A

## Analysis steps

1. Confirm the plan and batch with `tool_plan` action=resolve / action=data (summary), then read the batch CSV directly from `collected_data/<plan>/<batch>/`.
2. Write a Python script under `agent_workspace/scripts/` and run it with `tool_run_script` (bash cannot use the venv python). Scripts run with cwd=`agent_workspace/scripts`, so pass absolute CSV/PNG paths. For the standard chart, copy `../lab_agent/.pi/skills/data-analysis/scripts/plot_experiment.py` (self-contained) into `agent_workspace/scripts/` and run it with the absolute CSV path and an output PNG under `agent_workspace/exports/`. The runner points matplotlib's config and temp directories into `agent_workspace/.cache`, so no extra setup is needed.
3. For custom Python, use the write tool to create a script under `agent_workspace/scripts/`, then run it with `tool_run_script`. The project venv already provides pandas/matplotlib/numpy. The runner blocks writes outside `agent_workspace/` and credential-file reads. Write images/CSVs to `agent_workspace/exports/` and print metrics as a `__METRICS__` JSON line if useful.
4. Experiment data in `collected_data/` is the record; write derived files to `agent_workspace/exports/`.
5. Return saved metrics and export paths/URLs from the run. If an export URL is provided, show it as an image; do not invent a local file URL.

## Example analysis

Compute min/max/mean of each temperature, voltage and current column from a batch CSV with pandas, save a plot to `agent_workspace/exports/`, and print a `__METRICS__` JSON line.

## Common analysis tasks

- **Temperature trend**: plot a line chart for columns 6~11 (X axis uses the parsed Elapsed seconds).
- **Statistics**: min / max / mean / std of each temperature/voltage/current column.
- **Heating/cooling segmentation**: segment by the `Heat`/`Cool` column and actual Elapsed, and compute statistics for the heating and cooling segments separately.
- **Multi-batch comparison**: read multiple batch CSVs under the same plan and overlay them.
