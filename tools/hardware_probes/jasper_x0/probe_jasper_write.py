#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Idempotent write-path probe for Fluence Jasper X0.

SAFETY:
- Only writes values that are ALREADY the current values.
- Does NOT send :las:enab (emission enable) or open the shutter.
- Reads back every value before/after and skips a write if the current
  value does not match the expected value.
"""

import datetime
import json
import os
import re
import time

import serial

# The serial port is machine-specific: pass it, e.g. JASPER_PORT=COM7.
PORT = os.environ.get("JASPER_PORT", "")
BAUD = 115200
OUTDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
os.makedirs(OUTDIR, exist_ok=True)
STAMP = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
START = datetime.datetime.now()

WRITES = [
    {"key": "shutter_close",  "write": ":las:shut clos",       "readback": ":las:shut?",       "expected": "CLOSED"},
    {"key": "power_setpoint", "write": ":las:pow:setp 30 W",   "readback": ":las:pow:setp?",   "expected": "30 W"},
    {"key": "mode_power",     "write": ":las:mode pow",        "readback": ":las:mode?",       "expected": "POWER"},
    {"key": "pulse_div_1",    "write": ":puls:div 1",          "readback": ":puls:div?",       "expected": "1"},
    {"key": "pre_div_66",     "write": ":pre:div 66",          "readback": ":pre:div?",        "expected": "66"},
    {"key": "amod_0.4",       "write": ":puls:amod 0.4",       "readback": ":puls:amod?",      "expected": "0.4"},
    {"key": "burst_1",        "write": ":las:burst 1",         "readback": ":las:burst?",      "expected": "1"},
    {"key": "chirp_0",        "write": ":las:chirp:setp 0 PS2","readback": ":las:chirp:setp?", "expected": "0 PS2"},
]


def query(ser, cmd, timeout=2.0):
    ser.reset_input_buffer()
    ser.write((cmd + "\n").encode("ascii"))
    ser.flush()
    time.sleep(0.3)
    ser.timeout = timeout
    return ser.readline().decode("utf-8", errors="replace").strip()


def norm(value):
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def leading_number(value):
    m = re.match(r"^([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", (value or "").strip())
    return float(m.group(1)) if m else None


def matches(current, expected):
    c, e = norm(current), norm(expected)
    if c == e:
        return True
    cn, en = leading_number(c), leading_number(e)
    if cn is not None and en is not None:
        return abs(cn - en) <= max(1e-6, abs(en) * 1e-3)
    return False


def read_key_state(ser):
    return {
        "laser_status": query(ser, ":las?"),
        "emission_enabled": query(ser, ":las:enab?"),
        "shutter": query(ser, ":las:shut?"),
        "mode": query(ser, ":las:mode?"),
        "power_output": query(ser, ":las:pow?"),
        "power_setpoint": query(ser, ":las:pow:setp?"),
        "rep_rate": query(ser, ":las:reprate?"),
        "pre_div": query(ser, ":pre:div?"),
        "pulse_div": query(ser, ":puls:div?"),
        "pulse_amod": query(ser, ":puls:amod?"),
        "burst": query(ser, ":las:burst?"),
        "chirp_setpoint": query(ser, ":las:chirp:setp?"),
    }


def main():
    if not PORT:
        raise SystemExit("set JASPER_PORT to the laser's serial port, e.g. JASPER_PORT=COM7")
    records = []
    before = {}
    after = {}
    errors = []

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

        before = read_key_state(ser)
        print("BEFORE:", json.dumps(before, ensure_ascii=False))

        for item in WRITES:
            current = query(ser, item["readback"])
            rec = {
                "key": item["key"],
                "write_command": item["write"] + "; *STB?",
                "readback_command": item["readback"],
                "expected": item["expected"],
                "current_before": current,
                "skipped": False,
            }

            if not matches(current, item["expected"]):
                rec["skipped"] = True
                rec["skip_reason"] = "current value differs from expected; write not sent"
                records.append(rec)
                print(f"SKIP {item['key']}: current={current!r} expected={item['expected']!r}")
                continue

            status = query(ser, item["write"] + "; *STB?")
            time.sleep(0.2)
            current_after = query(ser, item["readback"])
            rec["status_byte_response"] = status
            rec["current_after"] = current_after
            rec["unchanged"] = matches(current_after, item["expected"])
            records.append(rec)
            print(
                f"TX {item['write']}; *STB? -> {status!r} | "
                f"readback {current_after!r} | unchanged={rec['unchanged']}"
            )
            time.sleep(0.1)

        # Drain error queue.
        for _ in range(30):
            resp = query(ser, ":syst:err?")
            errors.append(resp)
            print(f"TX :syst:err? -> {resp!r}")
            if not resp or re.match(r"^0\s*,", resp) or "No error" in resp:
                break

        after = read_key_state(ser)
        print("AFTER:", json.dumps(after, ensure_ascii=False))
    finally:
        ser.close()

    result = {
        "timestamp": START.isoformat(timespec="seconds"),
        "port": PORT,
        "baud": BAUD,
        "framing": "8N1",
        "safety": "idempotent writes only; no :las:enab command; shutter never opened",
        "before": before,
        "writes": records,
        "after": after,
        "error_queue": errors,
    }

    json_path = os.path.join(OUTDIR, f"jasper_x0_write_probe_{STAMP}.json")
    txt_path = os.path.join(OUTDIR, f"jasper_x0_write_probe_{STAMP}.txt")
    md_path = os.path.join(OUTDIR, f"jasper_x0_write_probe_{STAMP}.md")

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("# Jasper X0 idempotent write-path probe\n")
        f.write(f"# timestamp: {result['timestamp']}\n")
        f.write(f"# port: {PORT}, {BAUD} 8N1\n")
        f.write("# safety: writes set current values only; no :las:enab; shutter never opened\n\n")
        f.write("BEFORE: " + json.dumps(before, ensure_ascii=False) + "\n\n")
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.write("\nERROR QUEUE:\n")
        for e in errors:
            f.write(f"  {e}\n")
        f.write("\nAFTER: " + json.dumps(after, ensure_ascii=False) + "\n")

    md = []
    md.append("# Jasper X0 — 幂等写路径探测报告\n")
    md.append(f"- 时间：{result['timestamp']}")
    md.append(f"- 端口：{PORT}，{BAUD} 8N1")
    md.append("- 安全：只写入当前值；未发送 `:las:enab`；未打开快门\n")
    md.append("## 写命令结果\n")
    md.append("| 项目 | 写入命令 | 写前值 | `*STB?` 响应 | 写后值 | 未变化 |")
    md.append("|---|---|---|---|---|---|")
    for rec in records:
        md.append(
            f"| {rec['key']} | `{rec['write_command']}` | {rec.get('current_before','')} | "
            f"{rec.get('status_byte_response','SKIPPED')} | {rec.get('current_after','')} | "
            f"{rec.get('unchanged','—')} |"
        )
    md.append("\n## 写前 / 写后关键状态\n")
    md.append("| 项目 | 写前 | 写后 |")
    md.append("|---|---|---|")
    for key in before:
        md.append(f"| {key} | {before.get(key,'')} | {after.get(key,'')} |")
    md.append("\n## 错误队列\n")
    for e in errors:
        md.append(f"- {e}")
    md.append("\n## 说明\n")
    md.append("- `:las:enab` 的写路径仍未验证（出于安全原因未发送）。")
    md.append("- 快门命令 `:las:shut clos` 是关闭已关闭的快门，属于幂等操作。")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print("\nSAVED:")
    print(json_path)
    print(txt_path)
    print(md_path)


if __name__ == "__main__":
    main()
