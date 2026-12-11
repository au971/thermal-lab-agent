"""Fluence Jasper X0 controller (RS-232).

Read-only status monitoring plus two allowed write operations:
  - shutter open/close
  - laser power setpoint (0..max_power_w)

Emission enable/disable (:las:enab) is intentionally NOT implemented:
it is controlled from the Fluence GUI.

Firmware notes (from read-only and idempotent write probes):
  - the reprate query is ``:las:reprate?``; the manual's short ``:las:rep?``
    returns ``-113,"Undefined header"``;
  - without the COOLANT capability ``:env:flow?`` is unsupported, and
    ``:env:hum?`` is not implemented;
  - ``:las:pow?`` does not subtract the pulse-picker attenuation; the power at
    the specimen also needs ``:puls:amod?``;
  - ``:las:enab on`` takes about 26 s to reach ``ATSP``, so a driver timeout
    for it should be at least 60 s;
  - the power class (X0-30 / X0-60) cannot be read in software; check the
    nameplate.
"""

import copy
import datetime
import json
import os
import re
import threading
import time

import serial
import serial.tools.list_ports

from config import get

_ALLOWED_WRITE_RE = re.compile(
    r"^(?:"
    r":las:shut\s+(?:open|clos)"
    r"|:las:pow:setp\s+[0-9]+(?:\.[0-9]+)?(?:\s*W)?"
    r")$",
    re.IGNORECASE,
)

_ESSENTIAL_QUERIES = [
    ("status_byte", "*STB?"),
    ("laser_status", ":las?"),
    ("emission_enabled", ":las:enab?"),
    ("shutter", ":las:shut?"),
    ("power_output", ":las:pow?"),
    ("power_setpoint", ":las:pow:setp?"),
    ("rep_rate", ":las:reprate?"),
    ("amod", ":puls:amod?"),
    ("env_temp", ":env:temp?"),
]

_EXTRA_QUERIES = [
    ("mode", ":las:mode?"),
    ("current_actual", ":las:curr?"),
    ("current_setpoint", ":las:curr:setp?"),
    ("pre_div", ":pre:div?"),
    ("pulse_div", ":puls:div?"),
    ("amod_source", ":puls:amod:sour?"),
    ("gating", ":puls:gat?"),
    ("burst", ":las:burst?"),
    ("chirp", ":las:chirp?"),
]


def _leading_number(text):
    m = re.match(r"^([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", (text or "").strip())
    return float(m.group(1)) if m else None


class JasperController:
    def __init__(self):
        self.port = (get("jasper_port", "COM6") or "").strip()
        self.baud = int(get("jasper_baud", 115200))
        self.serial_number = get("jasper_serial_number", "")
        self.wavelength_nm = get("jasper_wavelength_nm", 1030)
        self.max_power_w = float(get("jasper_max_power_w", 30.0))
        self.poll_interval = float(get("jasper_poll_interval_sec", 1.0))

        self.ser = None
        self.connected = False
        self.idn = ""
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._poll_count = 0
        self._last_log = {}

        self._log_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "collected_data",
            "laser_events.jsonl",
        )

        self._status = {
            "id": "jasper",
            "label": "Jasper X0",
            "driver": "fluence_jasper_x0",
            "connected": False,
            "port": self.port,
            "state": "DISCONNECTED",
            "laser_status": "",
            "emission_enabled": False,
            "shutter": "UNKNOWN",
            "mode": "",
            "power_output_w": None,
            "power_setpoint_w": None,
            "current_a": None,
            "current_setpoint_a": None,
            "rep_rate_hz": None,
            "pre_div": None,
            "pulse_div": None,
            "amod": None,
            "amod_source": "",
            "gating": "",
            "burst": None,
            "chirp": "",
            "env_temp_c": None,
            "errors": [],
            "has_errors": False,
            "max_power_w": self.max_power_w,
            "wavelength_nm": self.wavelength_nm,
            "last_update": None,
            "idn": "",
            "serial_number": self.serial_number,
        }

    # ------------------------------------------------------------------ helpers
    def _num(self, key):
        return _leading_number(self._status.get(key))

    def _safe_query(self, cmd):
        with self._lock:
            if not self.ser or not self.ser.is_open:
                raise RuntimeError("Jasper serial port not connected")
            self.ser.reset_input_buffer()
            self.ser.write((cmd + "\n").encode("ascii"))
            self.ser.flush()
            return self.ser.readline().decode("utf-8", errors="replace").strip()

    def _command(self, cmd):
        cmd = cmd.strip()
        if not cmd.endswith("?") and not _ALLOWED_WRITE_RE.match(cmd):
            raise ValueError(f"Command not allowed by Jasper safety whitelist: {cmd}")
        full = cmd if cmd.endswith("?") else f"{cmd}; *STB?"
        return self._safe_query(full)

    def _drain_errors(self):
        errors = []
        for _ in range(20):
            try:
                resp = self._safe_query(":syst:err?")
            except Exception as e:
                errors.append(f"query failed: {e}")
                break
            if not resp:
                break
            if re.match(r"^0\s*,", resp) or "No error" in resp:
                break
            errors.append(resp)
        return errors

    def _derive_state(self):
        if not self.connected:
            return "DISCONNECTED"
        ls = str(self._status.get("laser_status", "")).upper()
        shutter = str(self._status.get("shutter", "")).upper()
        emission = bool(self._status.get("emission_enabled"))
        if ls in ("ENABLING", "DISABLING"):
            return ls
        if shutter == "OPEN":
            return "ON" if emission else "SHUTTER_OPEN"
        if emission and ls == "ATSP":
            return "STANDBY"
        if emission:
            return "ENABLED"
        return "OFF"

    def _log_event(self, event, extra=None):
        payload = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "event": event,
            "port": self.port,
            "state": self._status.get("state"),
            "emission_enabled": self._status.get("emission_enabled"),
            "shutter": self._status.get("shutter"),
            "power_setpoint_w": self._status.get("power_setpoint_w"),
            "power_output_w": self._status.get("power_output_w"),
            "rep_rate_hz": self._status.get("rep_rate_hz"),
            "wavelength_nm": self._status.get("wavelength_nm"),
            "errors": self._status.get("errors", []),
        }
        if extra:
            payload.update(extra)
        try:
            os.makedirs(os.path.dirname(self._log_path), exist_ok=True)
            with open(self._log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception as e:
            print(f"[Jasper] Failed to write laser event log: {e}")

    def _maybe_log_changes(self):
        current = {
            "state": self._status.get("state"),
            "emission_enabled": self._status.get("emission_enabled"),
            "shutter": self._status.get("shutter"),
            "power_setpoint_w": self._status.get("power_setpoint_w"),
            "has_errors": self._status.get("has_errors"),
        }
        if current != self._last_log:
            self._last_log = dict(current)
            self._log_event("status_change")

    # ------------------------------------------------------------------ status
    def _refresh_status(self, full=False):
        with self._lock:
            if not self.ser or not self.ser.is_open:
                self.connected = False
                self._status.update({
                    "connected": False,
                    "state": "DISCONNECTED",
                    "last_update": datetime.datetime.now().isoformat(timespec="seconds"),
                })
                return

            queries = _ESSENTIAL_QUERIES + (_EXTRA_QUERIES if full else [])
            results = {}
            try:
                for key, cmd in queries:
                    results[key] = self._safe_query(cmd)
            except Exception as e:
                print(f"[Jasper] Status query failed, marking disconnected: {e}")
                self._mark_disconnected()
                return

            status = self._status
            status["status_byte"] = results.get("status_byte", "")
            status["laser_status"] = results.get("laser_status", status.get("laser_status", ""))
            status["emission_enabled"] = str(results.get("emission_enabled", "")).strip() == "1"
            shutter = str(results.get("shutter", "")).strip().upper()
            status["shutter"] = "OPEN" if shutter.startswith("OPEN") else ("CLOSED" if shutter.startswith("CLOS") else "UNKNOWN")
            status["power_output_w"] = _leading_number(results.get("power_output"))
            status["power_setpoint_w"] = _leading_number(results.get("power_setpoint"))
            status["rep_rate_hz"] = _leading_number(results.get("rep_rate"))
            status["amod"] = _leading_number(results.get("amod"))
            status["env_temp_c"] = _leading_number(results.get("env_temp"))

            if full:
                status["mode"] = results.get("mode", "").strip()
                status["current_a"] = _leading_number(results.get("current_actual"))
                status["current_setpoint_a"] = _leading_number(results.get("current_setpoint"))
                status["pre_div"] = _leading_number(results.get("pre_div"))
                status["pulse_div"] = _leading_number(results.get("pulse_div"))
                status["amod_source"] = results.get("amod_source", "").strip()
                status["gating"] = results.get("gating", "").strip()
                status["burst"] = _leading_number(results.get("burst"))
                status["chirp"] = results.get("chirp", "").strip()

            errors = []
            stb = _leading_number(results.get("status_byte"))
            if stb is not None and int(stb) & 4:
                errors = self._drain_errors()
            else:
                try:
                    err = self._safe_query(":syst:err?")
                    if err and not re.match(r"^0\s*,", err) and "No error" not in err:
                        errors.append(err)
                        errors.extend(self._drain_errors())
                except Exception:
                    pass
            status["errors"] = errors
            status["has_errors"] = bool(errors)
            status["connected"] = True
            status["state"] = self._derive_state()
            status["last_update"] = datetime.datetime.now().isoformat(timespec="seconds")
            status["idn"] = self.idn

    def _mark_disconnected(self):
        self.connected = False
        try:
            if self.ser:
                self.ser.close()
        except Exception:
            pass
        self.ser = None
        self._status.update({
            "connected": False,
            "state": "DISCONNECTED",
            "shutter": "UNKNOWN",
            "last_update": datetime.datetime.now().isoformat(timespec="seconds"),
        })
        self._log_event("disconnected")

    # ------------------------------------------------------------------ connect
    def _probe_port(self, port):
        try:
            ser = serial.Serial(
                port=port,
                baudrate=self.baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=2.0,
                write_timeout=1.0,
            )
        except Exception:
            return None
        try:
            ser.reset_input_buffer()
            ser.write(b"*IDN?\n")
            ser.flush()
            line = ser.readline().decode("utf-8", errors="replace").strip()
            if "FLUENCE" in line.upper() and "JASPER" in line.upper():
                return ser, line
        except Exception:
            pass
        try:
            ser.close()
        except Exception:
            pass
        return None

    def _candidate_ports(self):
        candidates = []
        if self.port:
            candidates.append(self.port)
        for p in serial.tools.list_ports.comports():
            if p.vid == 0x067B and p.pid == 0x23A3:
                if p.device not in candidates:
                    candidates.append(p.device)
        return candidates

    def connect(self):
        with self._lock:
            if self.ser and self.ser.is_open:
                return True, f"Connected on {self.port}"
            for port in self._candidate_ports():
                probed = self._probe_port(port)
                if probed:
                    self.ser, self.idn = probed
                    self.port = port
                    self.connected = True
                    self._status["port"] = port
                    self._status["idn"] = self.idn
                    self._status["serial_number"] = self.serial_number
                    self._refresh_status(full=True)
                    if not self.connected:
                        return False, f"Opened {port} but status query failed"
                    self._log_event("connected")
                    return True, f"Connected on {port}: {self.idn}"
            self.connected = False
            self._status["connected"] = False
            self._status["state"] = "DISCONNECTED"
            self._status["port"] = self.port
            return False, "Jasper serial port not found (configured port and PL2303 VID/PID 067B:23A3 not available)."

    def start_monitor(self):
        if not self._monitor_thread.is_alive():
            self._monitor_thread.start()

    def _monitor_loop(self):
        while not self._stop_event.is_set():
            try:
                if not self.connected:
                    ok, _ = self.connect()
                    if not ok:
                        time.sleep(2.0)
                        continue
                self._poll_count += 1
                self._refresh_status(full=(self._poll_count % 5 == 0))
                self._maybe_log_changes()
            except Exception as e:
                print(f"[Jasper] Monitor error: {e}")
                self._mark_disconnected()
            time.sleep(max(0.2, self.poll_interval))

    # ------------------------------------------------------------------ getters
    def get_status(self):
        with self._lock:
            return copy.deepcopy(self._status)

    def is_connected(self):
        return bool(self.ser and self.ser.is_open and self.connected)

    # ------------------------------------------------------------------ writes
    def set_shutter(self, open_shutter: bool, confirm: bool = False):
        if open_shutter and not confirm:
            raise ValueError("Opening the Jasper shutter requires confirm=true")
        if not self.is_connected():
            raise RuntimeError("Jasper laser not connected")
        cmd = ":las:shut open" if open_shutter else ":las:shut clos"
        status = self._command(cmd)
        self._refresh_status(full=False)
        actual = str(self._status.get("shutter", "")).upper()
        expected = "OPEN" if open_shutter else "CLOSED"
        if actual != expected:
            raise RuntimeError(f"Shutter command sent but readback is {actual!r} (expected {expected}); status byte {status!r}")
        self._log_event("shutter_open" if open_shutter else "shutter_close")
        return self.get_status()

    def set_power(self, power_w: float):
        try:
            power_w = float(power_w)
        except (TypeError, ValueError):
            raise ValueError("power_w must be a number")
        if power_w < 0 or power_w > self.max_power_w:
            raise ValueError(f"power_w must be between 0 and {self.max_power_w:g} W")
        if not self.is_connected():
            raise RuntimeError("Jasper laser not connected")
        self._refresh_status(full=False)
        if str(self._status.get("shutter", "")).upper() == "OPEN":
            raise ValueError("Close the Jasper shutter before changing power")
        # Keep one decimal; the device accepts a W suffix.
        cmd = f":las:pow:setp {power_w:.1f} W"
        status = self._command(cmd)
        self._refresh_status(full=False)
        actual = self._status.get("power_setpoint_w")
        if actual is None or abs(float(actual) - power_w) > 0.2:
            raise RuntimeError(f"Power setpoint readback {actual!r} W does not match requested {power_w:g} W; status byte {status!r}")
        self._log_event("power_setpoint", {"requested_w": power_w, "readback_w": actual})
        return self.get_status()

    def close_shutter(self):
        if not self.is_connected():
            return self.get_status()
        try:
            return self.set_shutter(False)
        except Exception as e:
            print(f"[Jasper] Failed to close shutter: {e}")
            return self.get_status()

    def close(self):
        self._stop_event.set()
        with self._lock:
            try:
                if self.ser:
                    self.ser.close()
            except Exception:
                pass
            self.ser = None
            self.connected = False
            self._status["connected"] = False
            self._status["state"] = "DISCONNECTED"


jasper_ctrl = JasperController()
