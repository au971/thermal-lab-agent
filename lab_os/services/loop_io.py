"""Lab OS implementation of the loop's capability interface (``automation.loop_interface``).

This module owns every side effect the loop needs: cameras, VLM reads,
telemetry writes, DC/laser output and UI notifications. The orchestrator in
``automation.loop`` never imports it directly; the route wires it in.
"""

import threading

import services.experiment_service as experiment_service
from core.events import broadcast_event
from core.laser_controller import laser_ctrl
from core.power_supply import power_ctrl, read_voltage_current
from database import SessionLocal
from services.monitor_readings import MonitorReadings
from services.plan_service import find_best_matching_plan
from services.vlm_service import (
    analyze_current_frame_temperature,
    read_camera_temperature,
    vlm_node_config,
    wait_for_pending_workers,
)


class LabOsLoopIo:
    def __init__(self, video_manager):
        self.video_manager = video_manager
        self.run_state = experiment_service.get_run_state()

    # ---- state and lifecycle -------------------------------------------
    @property
    def state(self):
        return self.run_state.autonomous_state

    @property
    def stop_event(self):
        return self.run_state.autonomous_stop_event

    @property
    def pause_event(self):
        return self.run_state.autonomous_pause_event

    @property
    def resume_action(self):
        return self.run_state.resume_action

    def reset_run(self):
        self.run_state.autonomous_stop_event = threading.Event()
        self.run_state.autonomous_pause_event = threading.Event()
        self.state["phase"] = "idle"
        self.state["anomaly_message"] = None

    def claim_devices(self, plan, run_id):
        from services import hardware_ownership, leases

        owner = f"run:{plan.get('parent_run_id') or run_id}"
        return leases.Lease(hardware_ownership.loop_resources(plan), owner, "autonomous_loop",
                            note=f"autonomous loop {run_id}")

    def attach_thread(self, thread):
        self.run_state.autonomous_thread = thread

    def begin_run(self, plan_id):
        self.run_state.is_running = True
        self.run_state.runner = "agent-loop"
        self.run_state.plan_id = plan_id

    def finish_run(self):
        self.state["running"] = False
        self.run_state.is_running = False
        self.notify()

    def resume(self, action="continue"):
        self.run_state.resume_action = action
        if action == "stop":
            self.run_state.autonomous_stop_event.set()
        self.run_state.autonomous_pause_event.set()

    # ---- observation ----------------------------------------------------
    def read_temperature(self, cam_id, *, probe_interval=0, record_probe=False,
                         readouts=None):
        if readouts is None and record_probe:
            readouts = self.run_state.monitor_readings
        raw = None
        if readouts is not None:
            stamp = readouts.begin_sample([cam_id], probe_interval)
        try:
            result = read_camera_temperature(
                self.video_manager, cam_id, width=960, samples=1, track_freeze=True,
            )
            raw = result.get("temp_c")
            if raw is None or not result.get("valid"):
                return None
            raw = float(raw)
            return raw if raw > 0 else None
        except Exception as exc:
            print(f"[Autonomous] read_temperature({cam_id}) failed: {exc}")
            return None
        finally:
            if readouts is not None:
                readouts.record(cam_id, stamp, raw)

    def record_sample(self, plan_id, cam_id, batch_id, elapsed_sec, heat_sec,
                      cool_sec, current_volt, current_curr, sample_time):
        """Record one loop sample through the Lab OS VLM pipeline.

        A direct call with the arguments ``POST /api/vlm/record-sample`` used:
        a missing plan id falls back to the batch id, and the call returns
        without waiting for the OCR/write workers. There is no second attempt,
        so a slow sample is never written twice.
        """
        analyze_current_frame_temperature(
            self.video_manager, plan_id or batch_id, cam_id, batch_id, elapsed_sec,
            heat_sec=heat_sec, cool_sec=cool_sec,
            current_volt=current_volt, current_curr=current_curr,
            sample_time=sample_time,
        )

    def begin_batch(self, batch_id):
        self.run_state.monitor_readings = MonitorReadings(batch_id)

    def set_run_config(self, **values):
        vlm_node_config.update(values)

    def open_cameras(self, cams):
        for cam in cams:
            try:
                self.video_manager.toggle_stream(cam, True)
                print(f"[Autonomous] Camera {cam} opened")
            except Exception as exc:
                print(f"[Autonomous] Failed to open camera {cam}: {exc}")
        broadcast_event("state_changed", {"domain": "video"})

    def wait_for_cameras(self, cams, timeout=25):
        import time

        start = time.time()
        while time.time() - start < timeout:
            frames = self.video_manager.get_all_current_frames()
            if all(frames.get(cam) is not None for cam in cams):
                return True
            time.sleep(0.5)
        print(f"[Autonomous] Waiting for camera {list(cams)} first frame timed out ({timeout}s), continuing to sample")
        return False

    def wait_pending_workers(self):
        wait_for_pending_workers()

    # ---- output ---------------------------------------------------------
    def hardware_status(self, hardware, channel):
        parts = []
        if hardware in ("dc", "both"):
            if power_ctrl.is_connected():
                try:
                    v, c, on = power_ctrl.read_hardware_params(channel)
                    parts.append(f"Power connected ({channel} {v}V/{c}A {'on' if on else 'off'})")
                except Exception:
                    parts.append("Power connected")
            else:
                parts.append("Power not connected")
        if hardware in ("laser", "both"):
            ok, _ = laser_ctrl.connect()
            parts.append("Laser connected" if ok else "Laser not connected")
        return "; ".join(parts)

    def hardware_on(self, hardware, channel, voltage, current):
        try:
            if hardware in ("dc", "both"):
                power_ctrl.write_channel_params(channel, voltage, current, True)
                print(f"[Autonomous] Power on: channel {channel} {voltage}V/{current}A")
                broadcast_event("state_changed", {
                    "domain": "power", "channel": channel,
                    "voltage": voltage, "current": current,
                })
            if hardware in ("laser", "both"):
                if laser_ctrl.turn_on():
                    print("[Autonomous] Laser turned on")
                    broadcast_event("state_changed", {"domain": "laser"})
                else:
                    print("[Autonomous] Laser failed to turn on (not connected), skipping laser heating")
        except Exception as exc:
            print(f"[Autonomous] Hardware power-on failed: {exc}")

    def hardware_off(self):
        try:
            power_ctrl.write_channel_params("CH1", 0.0, 0.0, False)
            power_ctrl.write_channel_params("CH2", 0.0, 0.0, False)
        except Exception:
            pass
        try:
            laser_ctrl.turn_off()
        except Exception:
            pass
        broadcast_event("state_changed", {"domain": "power"})
        broadcast_event("state_changed", {"domain": "laser"})
        print("[Autonomous] Hardware turned off")

    def read_output(self, channel):
        return read_voltage_current(channel)

    # ---- Lab OS lookups and notifications -------------------------------
    def plan_name(self, plan_id):
        db = SessionLocal()
        try:
            plan = find_best_matching_plan(db, plan_id)
            return plan.name if plan else plan_id
        except Exception:
            return plan_id
        finally:
            db.close()

    def notify(self):
        broadcast_event("state_changed", {"domain": "experiment"})

    def broadcast(self, kind, payload):
        broadcast_event(kind, payload)
