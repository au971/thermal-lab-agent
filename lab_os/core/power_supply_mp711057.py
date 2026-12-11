"""Multicomp Pro MP711057 driver (USB-serial CH340, SCPI-style ASCII).

Verified on firmware V5.1.0:
  *IDN? -> multicomp pro,MP711057,<sn>,FV:V5.1.0
  VOLT / VOLT? ; CURR / CURR? ; MEAS:VOLT? / MEAS:CURR? / MEAS:POW?
  OUTP ON|OFF / OUTP? ; SYST:ERR?
  OVP/OCP can be written but not read back; list waveform is panel-only.
"""

import threading
import time

import serial
from serial.tools import list_ports

from config import get

PORTS_LOCK = threading.Lock()


class PowerControllerMP711057:
    MAX_VOLTAGE = 30.0
    MAX_CURRENT = 10.0

    def __init__(self, port: str = None, baud: int = None):
        self.port = port if port is not None else (get("mp711057_port") or "")
        self.baud = int(baud if baud is not None else (get("mp711057_baud") or 115200))
        self.inst = None
        self.idn = ""
        self.channel_states = {"MAIN": False}
        self._lock = threading.RLock()
        self._monitor_thread = threading.Thread(target=self._hotplug_monitor, daemon=True)
        self._stop = threading.Event()
        self._last_probe_error = 0.0

    # ---------- lifecycle ----------

    def start_monitor(self):
        if self._monitor_thread.is_alive():
            return
        self._stop.clear()
        # A stopped Thread object cannot be restarted; allocate a fresh one.
        if self._monitor_thread.ident is not None:
            self._monitor_thread = threading.Thread(
                target=self._hotplug_monitor, daemon=True)
        self._monitor_thread.start()

    def stop_monitor(self):
        self._stop.set()

    def is_monitoring(self) -> bool:
        return self._monitor_thread.is_alive() and not self._stop.is_set()

    def release(self):
        """Stop hotplug and free the serial port (output is forced OFF first)."""
        self._stop.set()
        with self._lock:
            if self.inst is not None:
                try:
                    self._write_locked("OUTP OFF")
                except Exception:
                    pass
            self._close_locked()
        if self._monitor_thread.is_alive() and threading.current_thread() is not self._monitor_thread:
            self._monitor_thread.join(timeout=2.0)

    def is_connected(self) -> bool:
        return self.inst is not None

    # ---------- low level ----------

    @staticmethod
    def _normalise_port(port: str) -> str:
        p = (port or "").strip()
        if p.upper().startswith("ASRL"):
            # ASRL8::INSTR -> COM8
            head = p.split("::")[0].replace("ASRL", "").strip()
            if head.isdigit():
                return f"COM{head}"
        return p

    def _candidate_ports(self):
        if self.port:
            return [self._normalise_port(self.port)]
        found = []
        try:
            for info in list_ports.comports():
                desc = (info.description or "").upper()
                if (info.vid == 0x1A86 and info.pid == 0x7523) or "CH340" in desc:
                    found.append(info.device)
        except Exception:
            pass
        return found

    def candidate_ports(self) -> list[str]:
        """Read-only port candidates; does not open the serial port."""
        return [str(item) for item in self._candidate_ports()]

    def _probe(self, port: str) -> str:
        ser = None
        try:
            ser = serial.Serial(port, self.baud, timeout=0.6, write_timeout=0.6)
            time.sleep(0.05)
            ser.reset_input_buffer()
            ser.write(b"*IDN?\n")
            return ser.readline().decode("ascii", errors="ignore").strip()
        except Exception as e:
            # Throttle: a busy/disconnected port would otherwise log every 1.5 s.
            now = time.time()
            if now - self._last_probe_error > 10:
                print(f"[MP711057] probe {port} failed: {e}")
                self._last_probe_error = now
            return ""
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass

    def _open_locked(self, port: str) -> bool:
        ser = None
        keep = False
        try:
            ser = serial.Serial(port, self.baud, timeout=1.0, write_timeout=1.0)
            time.sleep(0.1)
            ser.reset_input_buffer()
            ser.write(b"*IDN?\n")
            idn = ser.readline().decode("ascii", errors="ignore").strip()
            if "MP711057" not in idn.upper():
                return False
            self.inst = ser
            keep = True
            self.idn = idn
            self.channel_states["MAIN"] = False
            print(f"[MP711057] connected on {port}: {idn}")
            try:
                self._write_locked("OUTP OFF")
                print("[MP711057] safety interlock: output forced OFF")
            except Exception as e:
                print(f"[MP711057] safety interlock failed: {e}")
            return True
        except Exception as e:
            print(f"[MP711057] open {port} failed: {e}")
            return False
        finally:
            if ser is not None and not keep:
                try:
                    ser.close()
                except Exception:
                    pass

    def _close_locked(self):
        if self.inst is not None:
            try:
                self.inst.close()
            except Exception:
                pass
        self.inst = None
        self.idn = ""
        self.channel_states["MAIN"] = False

    def _query_locked(self, cmd: str) -> str:
        if self.inst is None:
            raise RuntimeError("MP711057 not connected")
        try:
            self.inst.reset_input_buffer()
        except Exception:
            pass
        self.inst.write((cmd + "\n").encode("ascii"))
        line = self.inst.readline().decode("ascii", errors="ignore").strip()
        if not line:
            raise RuntimeError(f"No response to {cmd}")
        return line

    def _write_locked(self, cmd: str):
        if self.inst is None:
            raise RuntimeError("MP711057 not connected")
        self.inst.write((cmd + "\n").encode("ascii"))

    # ---------- hotplug ----------

    def _hotplug_monitor(self):
        while not self._stop.is_set():
            time.sleep(1.5)
            if self._stop.is_set():
                break
            with self._lock:
                if self.inst is not None:
                    try:
                        self._query_locked("*IDN?")
                        continue
                    except Exception:
                        print("[MP711057] device unplugged, connection lost")
                        self._close_locked()
                for port in self._candidate_ports():
                    idn = self._probe(port)
                    if "MP711057" in idn.upper() and self._open_locked(port):
                        break

    # ---------- common controller interface ----------

    def read_hardware_params(self, channel: str = "MAIN", *, verify_output=False):
        with self._lock:
            if self.inst is None:
                raise RuntimeError("MP711057 not connected")
            v = self._query_locked("MEAS:VOLT?")
            c = self._query_locked("MEAS:CURR?")
            try:
                state = self._query_locked("OUTP?").strip().upper()
                if verify_output and state not in ("ON", "OFF", "1", "0"):
                    raise RuntimeError(f"Unrecognized output state: {state}")
                self.channel_states["MAIN"] = state.startswith("ON") or state == "1"
            except Exception:
                if verify_output:
                    raise
            return v, c, self.channel_states.get("MAIN", False)

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        with self._lock:
            if self.inst is None:
                raise RuntimeError("MP711057 not connected")
            voltage = max(0.0, min(float(voltage), self.MAX_VOLTAGE))
            current = max(0.0, min(float(current), self.MAX_CURRENT))
            self._write_locked(f"VOLT {voltage:.3f}")
            self._write_locked(f"CURR {current:.3f}")
            self._write_locked(f"OUTP {'ON' if is_on else 'OFF'}")
            self.channel_states["MAIN"] = bool(is_on)
            return {
                "status": "success",
                "device": "mp711057",
                "written": {
                    "channel": "MAIN",
                    "voltage": voltage,
                    "current": current,
                    "is_on": bool(is_on),
                },
            }

    def cut_output(self, channel: str = "MAIN") -> bool:
        with self._lock:
            if self.inst is None:
                return False
            try:
                self._write_locked("OUTP OFF")
                self.channel_states["MAIN"] = False
                return True
            except Exception as e:
                print(f"[MP711057] cut output failed: {e}")
                self._close_locked()
                return False

    # ---------- extended features ----------

    def read_power(self) -> str:
        with self._lock:
            return self._query_locked("MEAS:POW?")

    def read_setpoints(self):
        with self._lock:
            return self._query_locked("VOLT?"), self._query_locked("CURR?")

    def set_protection(self, ovp=None, ocp=None):
        # Verified on firmware V5.1.0: OVP/OCP write commands are silently
        # accepted but have no effect and cannot be read back.
        raise NotImplementedError("MP711057 does not expose OVP/OCP over the remote interface")

    def read_info(self):
        with self._lock:
            info = {"idn": self.idn, "firmware": "", "scpi_version": "", "error": "", "ovp": None, "ocp": None}
            if self.inst is None:
                return info
            try:
                info["idn"] = self._query_locked("*IDN?")
            except Exception:
                pass
            try:
                info["scpi_version"] = self._query_locked("SYST:VERS?")
            except Exception:
                pass
            try:
                info["error"] = self._query_locked("SYST:ERR?")
            except Exception:
                pass
            parts = [p.strip() for p in info["idn"].split(",")]
            if len(parts) >= 4:
                info["firmware"] = parts[3]
            return info
