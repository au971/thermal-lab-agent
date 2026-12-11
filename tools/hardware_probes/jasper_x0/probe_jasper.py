#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Read-only probe for Fluence Jasper X0 over RS-232.

SAFETY: this script sends ONLY query commands (ending with '?').
It never sends enable / shutter / setpoint / reset commands.
"""

import datetime
import json
import os
import re
import sys
import time

import serial

# The serial port is machine-specific: pass it, e.g. JASPER_PORT=COM7.
PORT = os.environ.get("JASPER_PORT", "")
BAUD = 115200
OUTDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
os.makedirs(OUTDIR, exist_ok=True)
STAMP = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
START = datetime.datetime.now()

# (key, command) — every command must be a query.
QUERIES = [
    ("identification", "*IDN?"),
    ("capabilities", ":syst:cap?"),
    ("status_byte", "*STB?"),
    ("laser_status", ":las?"),
    ("emission_enabled", ":las:enab?"),
    ("shutter", ":las:shut?"),
    ("operating_mode", ":las:mode?"),
    ("power_actual", ":las:pow?"),
    ("power_setpoint", ":las:pow:setp?"),
    ("current_actual", ":las:curr?"),
    ("current_setpoint", ":las:curr:setp?"),
    ("rep_rate", ":las:reprate?"),
    ("oscillator_frequency", ":osc:freq?"),
    ("preamplifier_divisor", ":pre:div?"),
    ("preamplifier_divisor_min", ":pre:div:min?"),
    ("preamplifier_divisor_max", ":pre:div:max?"),
    ("pulsepicker_divisor", ":puls:div?"),
    ("pulsepicker_divisor_active", ":puls:div:act?"),
    ("pulsepicker_amod", ":puls:amod?"),
    ("pulsepicker_amod_source", ":puls:amod:sour?"),
    ("pulsepicker_gating", ":puls:gat?"),
    ("chirp_actual", ":las:chirp?"),
    ("chirp_setpoint", ":las:chirp:setp?"),
    ("burst", ":las:burst?"),
    ("burst_min", ":las:burst:min?"),
    ("burst_max", ":las:burst:max?"),
    ("env_temperature", ":env:temp?"),
    ("system_timer", ":syst:time:tim?"),
]


def query(ser, cmd, timeout=2.0):
    assert cmd.endswith("?"), "read-only guard: only query commands are allowed"
    ser.reset_input_buffer()
    ser.write((cmd + "\n").encode("ascii"))
    ser.flush()
    time.sleep(0.12)
    ser.timeout = timeout
    return ser.readline().decode("utf-8", errors="replace").strip()


def parse_idn(text):
    parts = [p.strip() for p in text.split(",")]
    return {
        "vendor": parts[0] if len(parts) > 0 else None,
        "model": parts[1] if len(parts) > 1 else None,
        "serial_number": parts[2] if len(parts) > 2 else None,
        "firmware": parts[3] if len(parts) > 3 else None,
    }


def leading_number(text):
    m = re.match(r"^([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", (text or "").strip())
    return float(m.group(1)) if m else None


def main():
    if not PORT:
        raise SystemExit("set JASPER_PORT to the laser's serial port, e.g. JASPER_PORT=COM7")
    raw = []
    results = {}

    ser = serial.Serial(
        port=PORT,
        baudrate=BAUD,
        bytesize=serial.EIGHTBITS,
        parity=serial.PARITY_NONE,
        stopbits=serial.STOPBITS_ONE,
        timeout=2.0,
        write_timeout=1.0,
    )
    try:
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        time.sleep(0.2)

        for key, cmd in QUERIES:
            resp = query(ser, cmd)
            results[key] = resp
            raw.append({
                "timestamp": datetime.datetime.now().isoformat(timespec="milliseconds"),
                "command": cmd,
                "response": resp,
            })
            print(f"TX {cmd}\nRX {resp!r}")

        # Drain the error queue (read-only; does not clear it).
        errors = []
        for _ in range(20):
            resp = query(ser, ":syst:err?")
            errors.append(resp)
            raw.append({
                "timestamp": datetime.datetime.now().isoformat(timespec="milliseconds"),
                "command": ":syst:err?",
                "response": resp,
            })
            print(f"TX :syst:err?\nRX {resp!r}")
            if not resp or re.match(r"^0\s*,", resp) or "No error" in resp:
                break
        results["error_queue"] = errors
    finally:
        ser.close()

    idn = parse_idn(results.get("identification", ""))
    osc = leading_number(results.get("oscillator_frequency"))
    pre = leading_number(results.get("preamplifier_divisor"))
    puls = leading_number(results.get("pulsepicker_divisor"))
    calc_rep = (osc / pre / puls) if (osc and pre and puls) else None
    amod = leading_number(results.get("pulsepicker_amod"))
    power_actual = leading_number(results.get("power_actual"))
    amod_source = str(results.get("pulsepicker_amod_source", "")).upper()
    delivered_power = (
        power_actual * amod
        if (power_actual is not None and amod is not None and amod_source.startswith("INT"))
        else None
    )
    summary = {
        "timestamp": START.isoformat(timespec="seconds"),
        "port": PORT,
        "baud": BAUD,
        "framing": "8N1",
        "termination": "LF (\\n)",
        "idn": idn,
        "capabilities": results.get("capabilities"),
        "status_byte": results.get("status_byte"),
        "laser_status": results.get("laser_status"),
        "emission_enabled": results.get("emission_enabled"),
        "shutter": results.get("shutter"),
        "operating_mode": results.get("operating_mode"),
        "power_actual": results.get("power_actual"),
        "power_actual_w": leading_number(results.get("power_actual")),
        "power_setpoint": results.get("power_setpoint"),
        "power_setpoint_w": leading_number(results.get("power_setpoint")),
        "current_actual": results.get("current_actual"),
        "current_actual_a": leading_number(results.get("current_actual")),
        "current_setpoint": results.get("current_setpoint"),
        "current_setpoint_a": leading_number(results.get("current_setpoint")),
        "rep_rate": results.get("rep_rate"),
        "rep_rate_hz": leading_number(results.get("rep_rate")),
        "oscillator_frequency": results.get("oscillator_frequency"),
        "oscillator_frequency_hz": leading_number(results.get("oscillator_frequency")),
        "preamplifier_divisor": results.get("preamplifier_divisor"),
        "preamplifier_divisor_min": results.get("preamplifier_divisor_min"),
        "preamplifier_divisor_max": results.get("preamplifier_divisor_max"),
        "pulsepicker_divisor": results.get("pulsepicker_divisor"),
        "pulsepicker_divisor_active": results.get("pulsepicker_divisor_active"),
        "pulsepicker_amod": results.get("pulsepicker_amod"),
        "pulsepicker_amod_value": leading_number(results.get("pulsepicker_amod")),
        "pulsepicker_amod_source": results.get("pulsepicker_amod_source"),
        "pulsepicker_gating": results.get("pulsepicker_gating"),
        "chirp_actual": results.get("chirp_actual"),
        "chirp_setpoint": results.get("chirp_setpoint"),
        "burst": results.get("burst"),
        "burst_min": results.get("burst_min"),
        "burst_max": results.get("burst_max"),
        "env_temperature": results.get("env_temperature"),
        "env_temperature_c": leading_number(results.get("env_temperature")),
        "system_timer": results.get("system_timer"),
        "rep_rate_calculated_hz": calc_rep,
        "delivered_power_estimate_w": delivered_power,
        "notes": {
            "capabilities": "No COOLANT capability reported; :env:flow? is not supported by this unit.",
            "humidity": ":env:hum? is documented as not implemented.",
            "rep_rate_command": "This firmware responds to :las:reprate?; the short form :las:rep? returns -113 Undefined header.",
            "power_measurement": "LASer:POWer does not account for pulsepicker attenuation; delivered power is estimated as power_actual * PULSepicker:AMOD when AMOD source is INTERNAL.",
            "model_variant": "Cannot be determined from software; a 30 W setpoint is consistent with X0-30, but X0-60 can also run derated at 30 W. Check the nameplate.",
        },
        "error_queue": results.get("error_queue", []),
        "raw": raw,
    }

    json_path = os.path.join(OUTDIR, f"jasper_x0_probe_{STAMP}.json")
    txt_path = os.path.join(OUTDIR, f"jasper_x0_probe_{STAMP}.txt")
    md_path = os.path.join(OUTDIR, f"jasper_x0_probe_{STAMP}.md")

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("# Fluence Jasper X0 read-only probe\n")
        f.write(f"# timestamp: {summary['timestamp']}\n")
        f.write(f"# port: {PORT}, {BAUD} 8N1, LF\n")
        f.write("# safety: query-only; no enable/shutter/setpoint/reset commands\n\n")
        for item in raw:
            f.write(f"[{item['timestamp']}]\n")
            f.write(f"TX: {item['command']}\n")
            f.write(f"RX: {item['response']}\n\n")

    md = []
    md.append("# Fluence Jasper X0 — 只读探测报告\n")
    md.append(f"- 时间：{summary['timestamp']}")
    md.append(f"- 端口：{PORT}，{BAUD} 8N1，LF")
    md.append("- 安全：仅发送查询命令，未改变出光/快门/设定值\n")
    md.append("## 设备身份\n")
    md.append("| 项目 | 值 |")
    md.append("|---|---|")
    md.append(f"| 厂商 | {idn.get('vendor')} |")
    md.append(f"| 型号 | {idn.get('model')} |")
    md.append(f"| 序列号 | {idn.get('serial_number')} |")
    md.append(f"| 固件 | {idn.get('firmware')} |")
    md.append(f"| 能力集 | {summary['capabilities']} |")
    md.append("\n## 状态与参数\n")
    md.append("| 项目 | 响应 |")
    md.append("|---|---|")
    for key, cmd in QUERIES:
        if key == "identification":
            continue
        md.append(f"| `{cmd}` | {results.get(key, '')} |")
    md.append("\n## 计算值\n")
    md.append(f"- 重频（计算：osc / pre_div / pul_div）：{calc_rep:.3f} Hz" if calc_rep else "- 重频（计算）：N/A")
    md.append(f"- 脉冲选择器衰减：{amod}")
    md.append(f"- 估算到达样品功率（实际功率 × AMOD）：{delivered_power:.3f} W" if delivered_power is not None else "- 估算到达样品功率：N/A")
    md.append("\n## 固件差异与备注\n")
    for k, v in summary["notes"].items():
        md.append(f"- **{k}**：{v}")
    md.append("\n## 错误队列\n")
    for e in summary["error_queue"]:
        md.append(f"- {e}")
    md.append("\n## 安全提示\n")
    if str(summary.get("emission_enabled")) == "1" or str(summary.get("shutter")).upper() == "OPEN":
        md.append(f"> **注意：emission_enabled={summary.get('emission_enabled')}, shutter={summary.get('shutter')}。本次探测未做任何改变，请按实验室规程确认状态。**")
    else:
        md.append("当前出光使能关闭 / 快门关闭；本次探测未做任何改变。")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print("\nSAVED:")
    print(json_path)
    print(txt_path)
    print(md_path)
    if str(summary.get("emission_enabled")) == "1" or str(summary.get("shutter")).upper() == "OPEN":
        print("\nWARNING: emission_enabled=1 or shutter=OPEN. No changes were made.")


if __name__ == "__main__":
    main()
