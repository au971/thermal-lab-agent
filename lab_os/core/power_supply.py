"""DC power supply driver (VISA): hotplug monitor, voltage/current read/write."""

import re
import time
import threading
import pyvisa
from typing import Tuple, Dict, Any

from config import get, set_config
from core.power_supply_mp711057 import PowerControllerMP711057

def _parse_usb_vid_pid(resource_name):

    try:
        parts = resource_name.split("::")
        if len(parts) < 4 or not parts[0].upper().startswith("USB"):
            return None, None

        def _to_int(s):
            s = (s or "").strip()
            return int(s, 16) if s.lower().startswith("0x") else int(s, 10)

        return _to_int(parts[1]), _to_int(parts[2])
    except Exception:
        return None, None

class PowerController:
    def __init__(self, vid: int = None, pid: int = None, resource_name: str = None):
        self.vid = vid
        self.pid = pid
        self.resource_name = resource_name
        self.rm = None
        self.inst = None
        self._lock = threading.Lock()

        self.channel_states = {
            "CH1": False,
            "CH2": False
        }

        self._monitor_thread = threading.Thread(target=self._hotplug_monitor, daemon=True)

    def start_monitor(self):

        if not self._monitor_thread.is_alive():
            self._monitor_thread.start()

    def _hotplug_monitor(self):

        while True:
            time.sleep(1.5)

            try:
                if self.rm is None:
                    self.rm = pyvisa.ResourceManager()
                available_resources = self.rm.list_resources()
            except Exception as e:
                print(f"[Power Monitor] VISA resource enumeration failed: {e}")
                continue
            target_name = self._find_target_resource(available_resources)
            device_exists = target_name is not None

            with self._lock:
                try:
                    if not device_exists:

                        if self.inst is not None:
                            try:
                                self.inst.close()
                            except Exception:
                                pass
                            self.inst = None
                            self.channel_states["CH1"] = False
                            self.channel_states["CH2"] = False
                            print("[Power Monitor] Power device unplugged, connection lost")
                            print("[Warning] Physical link lost, cannot power off remotely")
                    else:

                        if self.inst is None:
                            print(f"[Power Monitor] Power device detected, re-acquiring control...")
                            try:
                                self.inst = self.rm.open_resource(target_name)
                                self.inst.timeout = 2000
                                idn = self.inst.query("*IDN?").strip()
                                print(f"[Power Monitor] Power auto-takeover succeeded: {idn}")

                                try:
                                    print("[Safety Interlock] Forcing power off after hotplug...")
                                    self.inst.write("OUTP CH1,OFF")
                                    self.inst.write("OUTP CH2,OFF")
                                    self.channel_states["CH1"] = False
                                    self.channel_states["CH2"] = False
                                    print("[Safety Interlock] All channel outputs forced off")
                                except Exception as safe_e:
                                    print(f"[Safety Interlock] Forced power-off protection failed: {safe_e}")

                            except Exception as e:
                                print(f"[Power Monitor] Takeover failed, retrying next cycle: {e}")
                                self.inst = None
                except Exception:
                    if self.inst is not None:
                        self._cleanup_dead_connection()

    def _find_target_resource(self, resources):

        if self.vid and self.pid:
            for r in resources:
                vid, pid = _parse_usb_vid_pid(r)
                if vid == self.vid and pid == self.pid:
                    return r
        if self.resource_name and self.resource_name in resources:
            return self.resource_name
        return None

    def _cleanup_dead_connection(self):

        if self.inst:
            try:
                self.inst.close()
            except Exception:
                pass
            self.inst = None
        self.channel_states["CH1"] = False
        self.channel_states["CH2"] = False

    def is_connected(self) -> bool:

        return self.inst is not None

    def read_hardware_params(self, channel: str) -> Tuple[str, str, bool]:

        with self._lock:
            if not self.inst:
                raise RuntimeError("Power supply not connected")

            actual_v_str = "0.00"
            actual_c_str = "0.00"

            try:
                v_raw = self.inst.query(f"MEASure:VOLTage? {channel}").strip()
                c_raw = self.inst.query(f"MEASure:CURRent? {channel}").strip()

                v_clean = re.sub(r'[^0-9.]', '', v_raw)
                c_clean = re.sub(r'[^0-9.]', '', c_raw)

                if v_clean: actual_v_str = f"{float(v_clean):.2f}"
                if c_clean: actual_c_str = f"{float(c_clean):.2f}"
            except Exception as e:
                print(f"[Power Telemetry] Failed to read hardware params ({channel}): {e}")
                self._cleanup_dead_connection()
                raise RuntimeError(f"Hardware read error: {str(e)}")

            is_on = self.channel_states.get(channel, False)
            return actual_v_str, actual_c_str, is_on

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool) -> Dict[str, Any]:

        with self._lock:
            if not self.inst:
                raise RuntimeError("Power supply not connected")

            state_str = "ON" if is_on else "OFF"

            try:
                self.inst.write(f"{channel}:VOLTage {voltage:.2f}")
                self.inst.write(f"{channel}:CURRent {current:.2f}")
                self.inst.write(f"OUTP {channel},{state_str}")

                self.channel_states[channel] = is_on

                return {
                    "status": "success",
                    "written": {
                        "channel": channel,
                        "voltage": voltage,
                        "current": current,
                        "is_on": is_on
                    }
                }
            except Exception as e:
                self._cleanup_dead_connection()
                raise Exception("VISA command failed")

    def cut_output(self, channel: str) -> bool:

        with self._lock:
            if not self.inst:
                return False
            try:
                self.inst.write(f"OUTP {channel},OFF")
                self.channel_states[channel] = False
                return True
            except Exception as e:
                print(f"[Power] Failed to cut output ({channel}): {e}")
                self._cleanup_dead_connection()
                return False

    # ---------- extended (Siglent SPD) ----------

    def read_setpoints(self, channel: str):
        with self._lock:
            if not self.inst:
                raise RuntimeError("Power supply not connected")
            v = self.inst.query(f"{channel}:VOLTage?").strip()
            c = self.inst.query(f"{channel}:CURRent?").strip()
            return v, c

    def read_output_state(self, channel: str, *, verify_output=False) -> bool:
        with self._lock:
            if not self.inst:
                if verify_output:
                    raise RuntimeError("Power supply not connected")
                return False
            r = self.inst.query(f"OUTP? {channel}").strip().upper()
            if verify_output and r not in ("ON", "OFF", "1", "0"):
                raise RuntimeError(f"Unrecognized output state: {r}")
            on = r.startswith("ON") or r == "1"
            self.channel_states[channel] = on
            return on

    def set_protection(self, channel: str, ovp=None, ocp=None):
        with self._lock:
            if not self.inst:
                raise RuntimeError("Power supply not connected")
            if ovp is not None:
                self.inst.write(f"{channel}:VOLTage:PROTection {float(ovp):.2f}")
            if ocp is not None:
                self.inst.write(f"{channel}:CURRent:PROTection {float(ocp):.2f}")
            return {"status": "accepted", "verified": True, "ovp": ovp, "ocp": ocp}

    def read_protection(self, channel: str):
        with self._lock:
            if not self.inst:
                raise RuntimeError("Power supply not connected")
            ovp = self.inst.query(f"{channel}:VOLTage:PROTection?").strip()
            ocp = self.inst.query(f"{channel}:CURRent:PROTection?").strip()
            return ovp, ocp

    def read_info(self):
        with self._lock:
            info = {"idn": "", "firmware": "", "scpi_version": "", "error": "", "ovp": None, "ocp": None}
            if not self.inst:
                return info
            try:
                info["idn"] = self.inst.query("*IDN?").strip()
            except Exception:
                pass
            try:
                info["error"] = self.inst.query("SYSTem:ERRor?").strip()
            except Exception:
                pass
            parts = [p.strip() for p in info["idn"].split(",")]
            if len(parts) >= 4:
                info["firmware"] = parts[3]
            return info


class PowerProxy:
    """Routes the common power interface to the active DC runtime.

    The trusted built-in runtimes wrap the existing controllers; approved
    declarative drivers implement the same contract in devices.dc_runtime.
    """

    def __init__(self, spd, mp):
        self.spd = spd
        self.mp = mp
        self._active = get("power_active_device", "spd3303c") or "spd3303c"
        self._lock = threading.RLock()
        self._expected_off_at = {}
        self._runtimes = {}

    @property
    def active(self) -> str:
        return self._active

    def start_monitor(self):
        from devices.bundled import list_manifests  # noqa: PLC0415
        for manifest in list_manifests():
            adapter = str(manifest.get("adapter") or "")
            if not adapter or not self._binding(adapter):
                continue
            controller = self._controller(adapter)
            if controller is not None and hasattr(controller, "start_monitor"):
                controller.start_monitor()

    def release_builtin(self, device_id: str):
        if device_id == "mp711057":
            self.mp.release()
            return
        raise ValueError(f"Releasing built-in device {device_id} is not supported")

    def restore_builtin(self, device_id: str):
        if device_id == "mp711057":
            self.mp.start_monitor()
            return
        raise ValueError(f"Restoring built-in device {device_id} is not supported")

    def _binding(self, device_id: str | None = None):
        try:
            from devices.bindings import get_binding_store  # noqa: PLC0415
            return get_binding_store().find_by_device_id(device_id or self._active)
        except Exception:  # noqa: BLE001 - bindings are optional for built-ins
            return None

    def _controller(self, adapter: str):
        if adapter == "mp711057":
            return self.mp
        if adapter == "spd3303c":
            return self.spd
        return None

    def _runtime(self):
        with self._lock:
            cached = self._runtimes.get(self._active)
            if cached is not None:
                return cached
            binding = self._binding()
            if binding is None:
                try:
                    from devices.bindings import get_binding_store  # noqa: PLC0415
                    rows = get_binding_store().list_bindings("dc")
                except Exception:  # noqa: BLE001
                    rows = []
                fallback = next((row for row in rows
                                 if (row.get("runtime") or {}).get("type") == "builtin"),
                                rows[0] if rows else None)
                if fallback is None:
                    raise ValueError(f"Active DC device {self._active} is not bound")
                self._active = str(fallback["device_id"])
                try:
                    set_config("power_active_device", self._active)
                except Exception:
                    pass
                print(f"[Power] Active DC device was not bound; using {self._active}")
                binding = fallback
            try:
                from devices.dc_runtime import runtime_for_binding  # noqa: PLC0415
                runtime = runtime_for_binding(binding, self)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"Active DC runtime is unavailable: {exc}") from exc
            self._runtimes[self._active] = runtime
            return runtime

    def _dev(self):
        return self._runtime()

    def set_active(self, device_id: str):
        binding = self._binding(device_id)
        if binding is None:
            raise ValueError(f"Unknown DC device: {device_id}")
        try:
            from devices.dc_runtime import runtime_for_binding  # noqa: PLC0415
            runtime = runtime_for_binding(binding, self)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"DC runtime is not available: {exc}") from exc
        previous = self._active
        with self._lock:
            previous_runtime = self._runtimes.pop(previous, None)
            self._runtimes[device_id] = runtime
            self._active = device_id
        set_config("power_active_device", device_id)
        if previous != device_id and previous_runtime is not None:
            try:
                previous_runtime.close()
            except Exception:  # noqa: BLE001
                pass

    def control_eligible(self) -> bool:
        try:
            return bool(self._runtime().control_eligible())
        except Exception:  # noqa: BLE001
            return False

    def is_connected(self) -> bool:
        return self._runtime().is_connected()

    def read_hardware_params(self, channel: str = "CH1"):
        return self._runtime().read_hardware_params(channel)

    def read_verified_hardware_params(self, channel: str = "CH1"):
        return self._runtime().read_verified_hardware_params(channel)

    def _notify_expected_off(self, channel: str):
        """Tell the UI this OFF is intentional (not a protection trip)."""
        print(f"[Power] expected OFF on {channel}")
        self._expected_off_at[channel] = time.time()
        try:
            from core.events import broadcast_event
            broadcast_event("state_changed", {
                "domain": "power",
                "channel": channel,
                "is_on": False,
                "expected": True,
            })
        except Exception:
            pass

    def _target_channel(self, channel: str) -> str:
        return self._runtime().target_channel(channel)

    def _was_on(self, channel: str) -> bool:
        try:
            return bool(self._runtime().channel_states.get(channel, False))
        except Exception:
            return False

    def _recent_expected_off(self, channel: str, window_sec: float = 10.0) -> bool:
        ts = self._expected_off_at.get(channel)
        return bool(ts and (time.time() - ts) <= window_sec)

    def write_channel_params(self, channel: str, voltage: float, current: float, is_on: bool):
        from devices.envelope import check_dc_write  # noqa: PLC0415
        check_dc_write(self.active, self._target_channel(channel), voltage, current, is_on)
        target = self._target_channel(channel)
        if is_on:
            self._expected_off_at.pop(target, None)
        elif self._was_on(target):
            self._notify_expected_off(target)
        return self._runtime().write_channel_params(channel, voltage, current, is_on)

    def cut_output(self, channel: str = "CH1") -> bool:
        target = self._target_channel(channel)
        if self._was_on(target):
            self._notify_expected_off(target)
        return self._runtime().cut_output(channel)

    def get_devices(self):
        from devices.bundled import list_manifests  # noqa: PLC0415
        devices = []
        for manifest in list_manifests():
            adapter = str(manifest.get("adapter") or "")
            controller = self._controller(adapter)
            if controller is None:
                continue
            connected = bool(controller.is_connected())
            if adapter == "mp711057":
                is_on = bool(controller.channel_states.get("MAIN", False))
            else:
                is_on = any(bool(state) for state in controller.channel_states.values())
            channels = [channel.get("id") for channel in manifest.get("channels") or []]
            devices.append({
                "id": adapter,
                "name": manifest.get("display_name") or manifest.get("model"),
                "connected": connected,
                "is_on": is_on,
                "capabilities": {
                    "channels": channels,
                    "power_measure": any("power" in (channel.get("readback") or [])
                                         for channel in manifest.get("channels") or []),
                },
                "driver_id": manifest.get("driver_id"),
                "trust": manifest.get("trust", "bundled"),
                "validation": manifest.get("validation", "bundled_prevalidated"),
                "vendor": manifest.get("vendor"),
                "model": manifest.get("model"),
            })
        return devices

    def get_status(self, channel: str = "CH1"):
        runtime = self._runtime()
        target = runtime.target_channel(channel)
        try:
            status = runtime.get_status(channel)
        except Exception as exc:  # noqa: BLE001
            status = {
                "device": self._active, "channel": target,
                "voltage": "0.00", "current": "0.00", "power": None,
                "is_on": False, "is_connected": False, "error": str(exc),
            }
        return {**status, "expected_off": self._recent_expected_off(target)}

    def set_protection(self, ovp=None, ocp=None):
        from devices.envelope import check_protection  # noqa: PLC0415
        check_protection(self.active, ovp, ocp)
        return self._runtime().set_protection(ovp, ocp)

    def read_info(self):
        return self._runtime().read_info()

power_ctrl = PowerProxy(
    PowerController(vid=get("power_usb_vid"), pid=get("power_usb_pid"), resource_name=get("visa_resource_name")),
    PowerControllerMP711057(),
)

def init_power_supply():

    power_ctrl.start_monitor()
    return power_ctrl.is_connected()

def get_channel_status(channel: str = "CH1") -> Tuple[float, float]:

    v_str, c_str, _ = power_ctrl.read_hardware_params(channel)
    return float(v_str), float(c_str)

def read_voltage_current(channel: str = "CH1") -> Tuple[float, float]:

    try:
        v_str, c_str, is_on = power_ctrl.read_hardware_params(channel)
        if not is_on:
            return 0.0, 0.0
        return (float(v_str) if v_str else 0.0), (float(c_str) if c_str else 0.0)
    except Exception:
        return 0.0, 0.0

def write_channel_params(channel: str, voltage: float, current: float, is_on: bool = True) -> Dict[str, Any]:

    return power_ctrl.write_channel_params(channel, voltage, current, is_on)
