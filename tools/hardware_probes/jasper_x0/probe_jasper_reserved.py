#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Reserved-command probe for Fluence Jasper X0.

Tests the previously unverified commands:
  :las:enab off/on
  :las:shut open/clos
  :las:curr:setp
  :puls:gat
  :puls:amod:sour

SAFETY:
- The shutter is opened ONLY while emission is disabled
  (:las:enab? == 0 and :las? is READY/NREADY).
- The shutter is closed immediately after the check.
- Emission is re-enabled at the end; the power setpoint is not changed.
- If disabling does not reach READY/NREADY, the shutter test is skipped.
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


def poll_until(ser, cmd, predicate, timeout_sec):
    start = time.time()
    last = ""
    while time.time() - start < timeout_sec:
        last = query(ser, cmd)
        if predicate(last):
            return last, time.time() - start
        time.sleep(0.25)
    return last, time.time() - start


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
        "pulse_amod_source": query(ser, ":puls:amod:sour?"),
        "pulse_gating": query(ser, ":puls:gat?"),
        "current_setpoint": query(ser, ":las:curr:setp?"),
        "burst": query(ser, ":las:burst?"),
        "chirp_setpoint": query(ser, ":las:chirp:setp?"),
    }


def main():
    if not PORT:
        raise SystemExit("set JASPER_PORT to the laser's serial port, e.g. JASPER_PORT=COM7")
    records = []
    errors = []
    before = {}
    after = {}
    shutter_opened = False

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

        if norm(before["emission_enabled"]) != "1" or norm(before["shutter"]) != "closed":
            print("ABORT: expected emission_enabled=1 and shutter=CLOSED; no commands sent.")
            return

        # 1) Disable emission while the shutter is closed.
        rec = {"step": "disable_emission", "command": ":las:enab off; *STB?"}
        rec["status_byte_response"] = query(ser, ":las:enab off; *STB?")
        state, elapsed = poll_until(
            ser, ":las?", lambda s: norm(s) in ("ready", "nready"), 30.0
        )
        rec["laser_status_after"] = state
        rec["elapsed_sec"] = round(elapsed, 2)
        rec["emission_enabled_after"] = query(ser, ":las:enab?")
        records.append(rec)
        disable_rec = rec
        print("DISABLE:", json.dumps(rec, ensure_ascii=False))

        safe_for_shutter = (
            norm(rec["emission_enabled_after"]) == "0"
            and norm(rec["laser_status_after"]) in ("ready", "nready")
        )

        # 2) Idempotent writes while emission is off.
        for key, cmd, readback, expected in [
            ("puls_gat_internal", ":puls:gat int", ":puls:gat?", "INTERNAL"),
            ("puls_amod_source_internal", ":puls:amod:sour int", ":puls:amod:sour?", "INTERNAL"),
            ("curr_setpoint_0a", ":las:curr:setp 0 A", ":las:curr:setp?", "0 A"),
        ]:
            pre = query(ser, readback)
            rec = {
                "step": key,
                "command": cmd + "; *STB?",
                "readback_command": readback,
                "expected": expected,
                "current_before": pre,
            }
            if not matches(pre, expected):
                rec["skipped"] = True
                rec["skip_reason"] = "current value differs; write not sent"
            else:
                rec["status_byte_response"] = query(ser, cmd + "; *STB?")
                time.sleep(0.2)
                rec["current_after"] = query(ser, readback)
                rec["unchanged"] = matches(rec["current_after"], expected)
            records.append(rec)
            print("WRITE:", json.dumps(rec, ensure_ascii=False))

        # 3) Shutter open/close test, ONLY with emission disabled.
        if safe_for_shutter:
            rec = {"step": "shutter_open_close"}
            rec["emission_enabled_before"] = query(ser, ":las:enab?")
            rec["laser_status_before"] = query(ser, ":las?")
            rec["open_status_byte_response"] = query(ser, ":las:shut open; *STB?")
            time.sleep(0.5)
            shutter_opened = True
            rec["shutter_after_open"] = query(ser, ":las:shut?")
            rec["close_status_byte_response"] = query(ser, ":las:shut clos; *STB?")
            time.sleep(0.5)
            rec["shutter_after_close"] = query(ser, ":las:shut?")
            shutter_opened = False
            records.append(rec)
            print("SHUTTER:", json.dumps(rec, ensure_ascii=False))
        else:
            records.append({
                "step": "shutter_open_close",
                "skipped": True,
                "skip_reason": "emission did not reach READY/NREADY; shutter not opened",
                "emission_enabled_after_disable": disable_rec.get("emission_enabled_after"),
                "laser_status_after_disable": disable_rec.get("laser_status_after"),
            })
            print("SHUTTER SKIPPED: emission did not reach READY/NREADY")

        # 4) Re-enable emission and wait for ATSP.
        rec = {"step": "enable_emission", "command": ":las:enab on; *STB?"}
        rec["status_byte_response"] = query(ser, ":las:enab on; *STB?")
        state, elapsed = poll_until(ser, ":las?", lambda s: norm(s) == "atsp", 60.0)
        rec["laser_status_after"] = state
        rec["elapsed_sec"] = round(elapsed, 2)
        rec["emission_enabled_after"] = query(ser, ":las:enab?")
        records.append(rec)
        print("ENABLE:", json.dumps(rec, ensure_ascii=False))

        # 5) Drain error queue.
        for _ in range(30):
            resp = query(ser, ":syst:err?")
            errors.append(resp)
            print(f"TX :syst:err? -> {resp!r}")
            if not resp or re.match(r"^0\s*,", resp) or "No error" in resp:
                break

        after = read_key_state(ser)
        print("AFTER:", json.dumps(after, ensure_ascii=False))
    finally:
        # Safety: never leave the shutter open.
        try:
            if shutter_opened:
                query(ser, ":las:shut clos; *STB?")
        except Exception:
            pass
        try:
            ser.close()
        except Exception:
            pass

    result = {
        "timestamp": START.isoformat(timespec="seconds"),
        "port": PORT,
        "baud": BAUD,
        "framing": "8N1",
        "safety": "shutter opened only while emission disabled; shutter closed immediately; power setpoint unchanged",
        "before": before,
        "steps": records,
        "after": after,
        "error_queue": errors,
    }

    json_path = os.path.join(OUTDIR, f"jasper_x0_reserved_probe_{STAMP}.json")
    txt_path = os.path.join(OUTDIR, f"jasper_x0_reserved_probe_{STAMP}.txt")
    md_path = os.path.join(OUTDIR, f"jasper_x0_reserved_probe_{STAMP}.md")

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("# Jasper X0 reserved-command probe\n")
        f.write(f"# timestamp: {result['timestamp']}\n")
        f.write(f"# port: {PORT}, {BAUD} 8N1\n")
        f.write("# safety: shutter opened only while emission disabled; power setpoint unchanged\n\n")
        f.write("BEFORE: " + json.dumps(before, ensure_ascii=False) + "\n\n")
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.write("\nERROR QUEUE:\n")
        for e in errors:
            f.write(f"  {e}\n")
        f.write("\nAFTER: " + json.dumps(after, ensure_ascii=False) + "\n")

    md = []
    md.append("# Jasper X0 — 保留命令测试报告\n")
    md.append(f"- 时间：{result['timestamp']}")
    md.append(f"- 端口：{PORT}，{BAUD} 8N1")
    md.append("- 安全：仅在出光关闭时开快门，随后立即关闭；功率设定未改变\n")
    md.append("## 步骤与结果\n")
    md.append("| 步骤 | 命令 | 结果 |")
    md.append("|---|---|---|")
    for rec in records:
        step = rec.get("step", "")
        cmd = rec.get("command", "")
        if rec.get("skipped"):
            res = "跳过：" + rec.get("skip_reason", "")
        else:
            parts = []
            for k in ("status_byte_response", "laser_status_after", "emission_enabled_after",
                      "current_after", "shutter_after_open", "shutter_after_close", "elapsed_sec"):
                if k in rec:
                    parts.append(f"{k}={rec[k]}")
            res = "; ".join(parts)
        md.append(f"| {step} | `{cmd}` | {res} |")
    md.append("\n## 写前 / 写后关键状态\n")
    md.append("| 项目 | 写前 | 写后 |")
    md.append("|---|---|---|")
    for key in before:
        md.append(f"| {key} | {before.get(key,'')} | {after.get(key,'')} |")
    md.append("\n## 错误队列\n")
    for e in errors:
        md.append(f"- {e}")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print("\nSAVED:")
    print(json_path)
    print(txt_path)
    print(md_path)


if __name__ == "__main__":
    main()
