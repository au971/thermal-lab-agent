"""Laser driver (CP2102 serial): hotplug auto-discovery, on/off/pulse."""

import sys
import serial
import serial.tools.list_ports
import time
import threading

def find_cp2102_port():

    ports = serial.tools.list_ports.comports()
    for p in ports:
        desc = (p.description or "").upper()
        hwid = (p.hwid or "").upper()

        if "CP2102" in desc or "SILICON LABS" in desc or "10C4" in hwid:
            return p.device
    return None

class LaserController:
    def __init__(self, baudrate=1200):
        self.baudrate = baudrate
        self.port = None
        self.ser = None
        self.is_on = False
        self._lock = threading.Lock()

        self._monitor_thread = threading.Thread(target=self._hotplug_monitor, daemon=True)

    def start_monitor(self):

        if not self._monitor_thread.is_alive():
            self._monitor_thread.start()

    def _hotplug_monitor(self):

        while True:
            time.sleep(1.5)

            with self._lock:
                if self.port is None:

                    detected_port = find_cp2102_port()
                    if detected_port:
                        print(f"[Laser Auto-Detect] Found CP2102 on {detected_port}, connecting...")
                        try:
                            self.ser = serial.Serial(detected_port, self.baudrate, timeout=1)
                            self.ser.break_condition = True
                            self.port = detected_port
                            self.is_on = False
                            print(f"[Laser Auto-Detect] Bound port {self.port}, laser off")
                        except Exception as e:
                            print(f"[Laser Auto-Detect] Failed to bind {detected_port}: {e}")
                            self.ser = None
                else:

                    active_ports = [p.device for p in serial.tools.list_ports.comports()]
                    if self.port not in active_ports:

                        if self.ser is not None:
                            try:
                                self.ser.close()
                            except:
                                pass
                            self.ser = None
                        print(f"[Laser Monitor] Module {self.port} unplugged, resetting state and waiting for reinsertion...")
                        self.port = None
                        self.is_on = False

    def connect(self):

        with self._lock:
            if self.ser and self.ser.is_open:
                return True, f"Connected automatically on {self.port}"
            return False, "CP2102 device not found or not plugged in."

    def turn_on(self):
        with self._lock:
            if not self.ser or not self.ser.is_open:
                print("Cannot turn on: laser module not connected (check CP2102 is plugged in).")
                return False
            try:
                self.ser.break_condition = False
                self.is_on = True
                return True
            except Exception as e:
                print(f"Serial write failed: {e}")
                self._cleanup_dead_connection()
                return False

    def turn_off(self):
        with self._lock:
            if not self.ser or not self.ser.is_open:
                self.is_on = False
                return True
            try:
                self.ser.break_condition = True
                self.is_on = False
                return True
            except Exception as e:
                print(f"Serial write failed: {e}")
                self._cleanup_dead_connection()
                return True

    def _cleanup_dead_connection(self):
        if self.ser:
            try:
                self.ser.close()
            except:
                pass
            self.ser = None
        self.port = None
        self.is_on = False

laser_ctrl = LaserController()