#!/usr/bin/env python3
"""Plot an experiment CSV: 6 temperature lines + voltage/current twin axis."""

import sys
import os
import json


# Self-contained copies of utils/time_utils.py so this script can be copied
# into agent_workspace/scripts and run by the probe runner (whose cwd is the
# probes directory, not the project root).
def parse_elapsed_sec(val):
    if not val:
        return 0.0
    try:
        return float(val)
    except (TypeError, ValueError):
        pass
    m, s = 0.0, 0.0
    val_str = str(val).lower()
    if "m" in val_str:
        parts = val_str.split("m")
        m = float(parts[0].strip() or 0)
        if "s" in parts[1]:
            s = float(parts[1].replace("s", "").strip() or 0)
    elif "s" in val_str:
        s = float(val_str.replace("s", "").strip() or 0)
    return m * 60.0 + s


def format_elapsed_str(seconds, interval=0):
    total_sec = max(0, int(round(seconds)))
    if total_sec == 0 and interval > 0 and interval % 60 == 0:
        return "0 m"
    m, s = divmod(total_sec, 60)
    if m > 0 and s > 0:
        return f"{m} m {s} s"
    if m > 0:
        return f"{m} m"
    return f"{s} s"


import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker

plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'Arial Unicode MS', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

def main():
    if len(sys.argv) < 3:
        print("Usage: python plot_experiment.py <csv_path> <output_png_path> [continuous|independent]")
        sys.exit(1)

    csv_path = sys.argv[1]
    out_png = sys.argv[2]
    mode = sys.argv[3] if len(sys.argv) > 3 else "independent"
    title = sys.argv[4] if len(sys.argv) > 4 else None

    try:
        chart_config = json.loads(os.environ.get("LAB_CHART_CONFIG", "{}"))
    except Exception:
        chart_config = {}

    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    cols = list(df.columns)
    temp_cols = cols[6:12] if len(cols) >= 12 else []
    volt_col = cols[12] if len(cols) > 12 else None
    curr_col = cols[13] if len(cols) > 13 else None

    data_labels = chart_config.get("data_labels") or []
    voltage_label = chart_config.get("voltage_label") or (volt_col or "Voltage (V)")
    current_label = chart_config.get("current_label") or (curr_col or "Current (A)")
    left_yaxis_label = chart_config.get("left_yaxis_label") or "Temperature"
    xaxis_label = chart_config.get("xaxis_label") or "Time (min)"
    temp_labels = data_labels if len(data_labels) == len(temp_cols) else temp_cols

    columns = chart_config.get("columns") or []

    if columns:
        kept = [(c, temp_labels[i]) for i, c in enumerate(temp_cols) if f"data{i+1}" in columns]
        temp_cols = [c for c, _ in kept]
        temp_labels = [l for _, l in kept]
        show_volt = "voltage" in columns
        show_curr = "current" in columns
    else:
        show_volt = True
        show_curr = True

    df["_sec"] = df["Elapsed"].map(parse_elapsed_sec)

    if mode == "independent" and len(df) > 0:
        first_sec = df["_sec"].iloc[0]
        df["_sec"] = (df["_sec"] - first_sec).clip(lower=0)

    x_unit = (chart_config.get("x_unit") or "auto").lower()
    span_sec = float(df["_sec"].max() - df["_sec"].min()) if len(df) > 1 else 0
    if x_unit == "sec":
        x = df["_sec"]
        xlabel = f"{xaxis_label} (s)"
    elif x_unit == "min":
        x = df["_sec"] / 60.0
        xlabel = f"{xaxis_label} (min)"
    elif span_sec >= 60:
        x = df["_sec"] / 60.0
        xlabel = f"{xaxis_label} (min)"
    else:
        x = df["_sec"]
        xlabel = f"{xaxis_label} (s)"

    fig, ax1 = plt.subplots(figsize=(12, 6))
    color = chart_config.get("color") or None
    for c, label in zip(temp_cols, temp_labels):
        ax1.plot(x, pd.to_numeric(df[c], errors="coerce"), label=label, marker=".", markersize=8, color=color)
    ax1.set_xlabel(xlabel)
    ax1.set_ylabel(left_yaxis_label)
    ax1.legend(loc="upper left", fontsize="small")
    ax1.grid(True, alpha=0.3)

    x_tick = chart_config.get("x_tick")
    if x_tick is not None:
        ax1.xaxis.set_major_locator(mticker.MultipleLocator(float(x_tick)))

        ax1.tick_params(axis='x', labelrotation=0, labelsize=9)
    else:
        ax1.xaxis.set_major_locator(mticker.MaxNLocator(integer=True))

    y_tick = chart_config.get("y_tick")
    if y_tick is not None:
        ax1.yaxis.set_major_locator(mticker.MultipleLocator(float(y_tick)))

    has_volt = bool(volt_col) and show_volt
    has_curr = bool(curr_col) and show_curr
    if has_volt or has_curr:
        ax2 = ax1.twinx()
        ylabel_parts = []
        if has_volt:
            ax2.plot(x, pd.to_numeric(df[volt_col], errors="coerce"),
                     label=voltage_label, color="tab:red", linestyle="--", linewidth=1)
            ylabel_parts.append(voltage_label)
        if has_curr:
            ax2.plot(x, pd.to_numeric(df[curr_col], errors="coerce"),
                     label=current_label, color="tab:orange", linestyle="--", linewidth=1)
            ylabel_parts.append(current_label)
        ax2.set_ylabel(" / ".join(ylabel_parts))
        ax2.legend(loc="upper right", fontsize="small")

    plt.title(title or os.path.basename(csv_path))
    plt.tight_layout()

    out_dir = os.path.dirname(out_png)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    plt.savefig(out_png, dpi=120)
    print(f"Chart generated: {out_png}")

    print("\nTemperature Statistics Summary")
    for c in temp_cols:
        s = pd.to_numeric(df[c], errors="coerce")
        print(f"{c}: min={s.min():.2f} max={s.max():.2f} mean={s.mean():.2f}")

    print("\nHeating/Cooling Duration (set vs actual)")
    try:
        start_mode = str(df["Start Mode"].iloc[0]) if "Start Mode" in cols else "?"
        heat_set = parse_elapsed_sec(df["Heat"].iloc[0]) if "Heat" in cols else 0
        cool_set = parse_elapsed_sec(df["Cool"].iloc[0]) if "Cool" in cols else 0
        actual_total = float(df["_sec"].max())
        actual_heat = min(actual_total, heat_set)
        actual_cool = min(max(0, actual_total - heat_set), cool_set)
        print(f"Start mode: {start_mode}")
        print(f"Set heating: {format_elapsed_str(heat_set)} / Actual heating: {format_elapsed_str(actual_heat)}")
        print(f"Set cooling: {format_elapsed_str(cool_set)} / Actual cooling: {format_elapsed_str(actual_cool)}")
    except Exception as e:
        print(f"(Failed to parse heating/cooling duration: {e})")

if __name__ == "__main__":
    main()
