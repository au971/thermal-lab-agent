"""Real capability provider for agent-authored protocols.

Every actuation goes through the hardware layer: a device lease held by the
protocol's owner (``run:<run_id>``, shared with its child runs) and, for DC,
the safety envelope at ``PowerProxy``. Capabilities: temperature and device
reads, closed-loop heating and the loop/spec/steady-state executors as child
runs, open-loop DC output, the 808 nm module, the Jasper shutter and power
setpoint (Jasper emission stays GUI-only), and ``all_off``.
"""

import time

from automation import controller
from automation.evidence import uncertainty_from_result
from lab_sdk.errors import ProtocolBudgetExceeded, ProtocolCancelled, ProtocolError


def _declared_note(kwargs):
    """The caller's environment_note, or None when it declared nothing."""
    return str(kwargs.get("environment_note") or "").strip() or None


class ProtocolCapabilityProvider:
    def __init__(self, devices=None, safety=None, cancel_event=None,
                 run_id=None, max_seconds=7200, plan_id=None, control=None,
                 campaign_id=None, session_id=None):
        self.declared_devices = list(devices or [])
        self.safety = dict(safety or {})
        self.cancel_event = cancel_event
        self.run_id = run_id
        self.plan_id = plan_id
        self.campaign_id = campaign_id
        self.session_id = session_id
        self.control = control or {"pause": None, "skip": None, "variables": {}}
        self.deadline = time.monotonic() + max(1.0, float(max_seconds))
        # Every child measurement is a new run; only a retransmitted request
        # with the same sequence number may reuse an existing proposal.
        self._child_seq = 0
        # Resources this protocol switched on itself; put back in their safe
        # state when the protocol ends (see ``safe_end``).
        self.energized = []

    # ---- helpers --------------------------------------------------------
    def _check_cancel(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise ProtocolCancelled("protocol stopped by the operator")

    def _check_deadline(self):
        if time.monotonic() > self.deadline:
            raise ProtocolBudgetExceeded("protocol exceeded its time budget")
        self._check_cancel()

    def _temperature(self, cam_id):
        from core.video import get_video_manager
        from services.vlm_service import read_camera_temperature

        result = read_camera_temperature(
            get_video_manager(), cam_id, width=960, samples=1, track_freeze=True,
        )
        value = result.get("temp_c") if result.get("valid") else None
        return {"value": value, "unit": "°C", "valid": bool(result.get("valid")),
                "error": result.get("error")}

    def _power(self, channel):
        from core.power_supply import power_ctrl

        voltage, current, is_on = power_ctrl.read_hardware_params(channel)
        return {"voltage_v": float(voltage or 0), "current_a": float(current or 0),
                "is_on": bool(is_on), "unit": "V/A"}

    def _device(self, device_id):
        from devices.service import get_registry

        adapter = get_registry().get(device_id)
        if adapter is None:
            raise ProtocolError(f"Unknown device '{device_id}'")
        return adapter

    @property
    def owner(self):
        return f"run:{self.run_id}" if self.run_id else "protocol:adhoc"

    def _hold(self, *resources):
        """Lease ``resources`` for this protocol (no-op when already held)."""
        from services import leases

        try:
            leases.acquire(list(resources), self.owner, "protocol")
        except leases.HardwareBusyError as exc:
            raise ProtocolError(str(exc)) from exc

    def _energize(self, resource):
        if resource not in self.energized:
            self.energized.append(resource)

    def safe_end(self):
        """Switch off everything this protocol switched on. Never raises."""
        from services import leases

        done = {}
        for resource in self.energized:
            done[resource] = leases.safe_action(resource)
        self.energized = []
        return done

    @staticmethod
    def _laser_resource(device_id):
        name = str(device_id or "").strip().lower()
        if name in ("jasper", "laser:jasper"):
            return "laser:jasper"
        if name in ("808", "laser", "laser:808", "module", "laser:module"):
            return "laser:808"
        raise ProtocolError(f"Unknown laser '{device_id}' (use 'laser:808' or 'laser:jasper')")

    def _child_request(self, kind):
        self._child_seq += 1
        return f"protocol:{self.run_id}:{kind}:{self._child_seq}"

    # ---- protocol API ---------------------------------------------------
    def read(self, capability, **kwargs):
        self._check_deadline()
        name = str(capability or "").lower()
        if name in ("temperature", "temp"):
            result = self._temperature(str(kwargs.get("cam_id") or "cam2"))
            self._record_quality(result)
            return result
        if name in ("power_output", "output", "dc_output"):
            return self._power(str(kwargs.get("channel") or "CH1"))
        if name == "device_state":
            adapter = self._device(str(kwargs.get("device_id") or ""))
            return adapter.describe(include_state=True)
        if name in ("laser", "laser:808", "808"):
            return self._laser_808_status()
        if name in ("jasper", "laser:jasper"):
            from core.jasper_controller import jasper_ctrl
            return jasper_ctrl.get_status()
        from devices.service import get_registry
        adapter = get_registry().get(str(capability))
        if adapter is not None:
            return adapter.describe(include_state=True)
        raise ProtocolError(
            f"Unknown capability '{capability}'; use temperature, power_output, laser, "
            "jasper, device_state or a device id from lab.devices()")

    def devices(self):
        from devices.service import get_registry
        return get_registry().describe_all(include_state=False)

    # ---- open-loop actuation ---------------------------------------------
    def set_output(self, channel="CH1", voltage=0.0, current=0.0, on=True):
        self._check_deadline()
        from core.power_supply import power_ctrl
        from services import leases

        channel = str(channel)
        resource = leases.dc(channel, device_id=power_ctrl.active)
        self._hold(resource)
        try:
            power_ctrl.write_channel_params(channel, float(voltage), float(current), bool(on))
        except ValueError as exc:  # SafetyEnvelopeError and bad numbers
            raise ProtocolError(str(exc)) from exc
        if on:
            self._energize(resource)
        return {"device_id": power_ctrl.active, "channel": channel,
                "requested": {"voltage_v": float(voltage), "current_a": float(current), "on": bool(on)},
                **self._power(channel)}

    def all_off(self):
        """DC outputs off, 808 off, Jasper shutter closed -- except devices another run holds."""
        from core.power_supply import power_ctrl
        from services import leases

        result = {}
        for resource in (leases.dc("CH1", device_id=power_ctrl.active),
                         leases.dc("CH2", device_id=power_ctrl.active),
                         "laser:808", "laser:jasper"):
            holder = leases.holder(resource)
            if holder and holder["owner"] != self.owner:
                result[resource] = f"skipped: held by {holder['owner']}"
                continue
            result[resource] = "off" if leases.safe_action(resource) else "failed"
            if resource in self.energized:
                self.energized.remove(resource)
        return result

    def _laser_808_status(self):
        from core.laser_controller import laser_ctrl
        connected = laser_ctrl.ser is not None and laser_ctrl.ser.is_open
        return {"is_on": bool(laser_ctrl.is_on), "connected": bool(connected)}

    def laser(self, on):
        """Switch the 808 nm module."""
        self._check_deadline()
        from core.laser_controller import laser_ctrl

        self._hold("laser:808")
        ok = laser_ctrl.turn_on() if on else laser_ctrl.turn_off()
        if not ok:
            raise ProtocolError("808 nm laser is not connected")
        if on:
            self._energize("laser:808")
        return self._laser_808_status()

    def jasper_shutter(self, state):
        self._check_deadline()
        from core.jasper_controller import jasper_ctrl

        state = str(state or "").strip().lower()
        if state not in ("open", "close", "closed"):
            raise ProtocolError("jasper_shutter state must be 'open' or 'close'")
        self._hold("laser:jasper")
        opening = state == "open"
        try:
            status = jasper_ctrl.set_shutter(opening, confirm=True)
        except (ValueError, RuntimeError) as exc:
            raise ProtocolError(f"Jasper shutter: {exc}") from exc
        if opening:
            self._energize("laser:jasper")
        return status

    def jasper_power(self, power_w):
        self._check_deadline()
        from core.jasper_controller import jasper_ctrl

        self._hold("laser:jasper")
        try:
            return jasper_ctrl.set_power(float(power_w))
        except (ValueError, RuntimeError) as exc:
            raise ProtocolError(f"Jasper power: {exc}") from exc

    def ensure(self, condition, **kwargs):
        self._check_deadline()
        if isinstance(condition, bool):
            # Predicate form: `lab.ensure(r["valid"], reason="...")`.
            if condition:
                return {"checked": True, "condition": "assertion"}
            raise ProtocolError(str(kwargs.get("reason") or "protocol assertion failed"))
        name = str(condition or "").lower()
        if name in ("output_off", "dc_off"):
            readback = self._power(str(kwargs.get("channel") or "CH1"))
            if readback["is_on"] or readback["voltage_v"] > 0.01 or readback["current_a"] > 0.001:
                raise ProtocolError("DC output is not off")
            return {"checked": True, "condition": "output_off", **readback}
        if name in ("shutter_closed", "laser_shutter_closed"):
            from core.jasper_controller import jasper_ctrl
            shutter = str((jasper_ctrl.get_status() or {}).get("shutter") or "UNKNOWN").upper()
            if shutter != "CLOSED":
                raise ProtocolError(f"Jasper shutter is not closed (readback {shutter})")
            return {"checked": True, "condition": "shutter_closed", "shutter": shutter}
        if name in ("laser_off", "808_off"):
            status = self._laser_808_status()
            if status["is_on"]:
                raise ProtocolError("808 nm laser is on")
            return {"checked": True, "condition": "laser_off", **status}
        raise ProtocolError(f"Unknown safety condition '{condition}'")

    def controlled_heat(self, target_c, max_power_w, ramp_sec=100.0,
                        hold_sec=0.0, cool_sec=0.0, cam_id="cam2",
                        channel="CH1", profile_name=None, sample_sec=10.0,
                        **kwargs):
        self._check_deadline()
        target = float(target_c)
        limits = controller.device_safety_limits()
        max_temp = float(self.safety.get("max_temp_c", limits["max_temp_c"]))
        max_power = float(self.safety.get("max_power_w", limits["max_power_w"]))
        if not 0 < target < max_temp:
            raise ProtocolError(f"target_c must be in (0, {max_temp})")
        if not 1 <= float(max_power_w) <= max_power:
            raise ProtocolError(f"max_power_w must be in [1, {max_power}]")
        cfg = {
            "cam_id": str(cam_id), "channel": str(channel),
            "target_c": target, "ramp_sec": float(ramp_sec),
            "hold_sec": float(hold_sec), "cool_sec": float(cool_sec),
            "sample_sec": float(sample_sec), "max_power_w": float(max_power_w),
            "max_temp_c": max_temp, "profile_name": profile_name,
            # A declared physical condition only (e.g. "fan on"). Any note marks
            # the profile candidate as disturbed, so the protocol never tags its
            # own runs here (otherwise every protocol fit is refused).
            "environment_note": _declared_note(kwargs), "plan_id": self.plan_id,
            # Share the protocol's device leases instead of competing with them.
            "lease_owner": f"run:{self.run_id}" if self.run_id else None,
        }
        result = self._run_controller(
            cfg, float(ramp_sec) + float(hold_sec) + float(cool_sec) + 900.0, "controlled_heat")
        result["data_quality"] = self._data_quality(result)
        result["uncertainty"] = uncertainty_from_result(result)
        return result

    def calibrate(self, cam_id="cam2", power_w=5.0, duration_sec=120.0,
                  max_power_w=6.0, channel="CH1", profile_name=None, **kwargs):
        """Fixed low-power step that fits the specimen's thermal model (C, k).

        Returns the controller result; its ``profile_candidate`` is not active
        until it is promoted.
        """
        self._check_deadline()
        limits = controller.device_safety_limits()
        power = float(power_w)
        cap = float(max_power_w)
        if not 0 < power <= cap <= limits["max_power_w"]:
            raise ProtocolError(f"need 0 < power_w <= max_power_w <= {limits['max_power_w']}")
        duration = float(duration_sec)
        if not 10 <= duration <= 300:
            raise ProtocolError("duration_sec must be in [10, 300]")
        cfg = {
            "mode": "calibration", "cam_id": str(cam_id), "channel": str(channel),
            "power_w": power, "duration_sec": duration, "max_power_w": cap,
            "profile_name": profile_name, "plan_id": self.plan_id,
            "environment_note": _declared_note(kwargs),
            "lease_owner": f"run:{self.run_id}" if self.run_id else None,
        }
        return self._run_controller(cfg, duration + 600.0, "calibrate")

    def _run_controller(self, cfg, wait_budget, label):
        """Start the temperature controller and wait for it as part of this protocol."""
        response = controller.start_control(cfg)
        self.checkpoint()
        initial_id = (controller.get_last_result() or {}).get("run_id")
        settle_deadline = time.monotonic() + 15.0
        while time.monotonic() < settle_deadline:
            self._check_deadline()
            if controller.get_status().get("running"):
                break
            if (controller.get_last_result() or {}).get("run_id") != initial_id:
                break
            time.sleep(0.1)
        deadline = time.monotonic() + wait_budget
        while time.monotonic() < deadline:
            self._check_deadline()
            self.checkpoint()
            if self.stop_requested():
                controller.stop_control()
            status = controller.get_status()
            if not status.get("running"):
                break
            time.sleep(1.0)
        else:
            controller.stop_control()
            raise ProtocolError(f"{label} did not finish within its budget")
        result = controller.get_last_result() or {}
        result = {**result, "started": bool(response)}
        if self.stop_requested():
            raise ProtocolCancelled(f"{label} stopped by the operator")
        return result

    def run_loop(self, rounds, hardware="vlm_only", plan_id=None, **kwargs):
        """Run the existing loop executor as a silent child run."""
        self._check_deadline()
        from automation import loop as loop_engine
        from automation.runs import service as runs
        from core.video import get_video_manager
        from services.loop_io import LabOsLoopIo

        plan = {
            "rounds": rounds, "hardware": hardware or "vlm_only",
            "plan_id": plan_id, "agent_silent": True,
            "parent_run_id": self.run_id,
        }
        for key in ("sample_interval_sec", "probe_interval_sec", "channel",
                    "voltage", "current", "end_at"):
            if kwargs.get(key) is not None:
                plan[key] = kwargs[key]
        io = LabOsLoopIo(get_video_manager())
        runner = loop_engine.start(io, plan, campaign_id=None)
        if runner is None:
            raise ProtocolError("The loop executor is already running")
        child_id = runner.run_id

        def stop_child():
            loop_engine.stop(io)

        state = self._wait_child(child_id, runs, stop_child)
        # Per-round facts from the stored telemetry, after the loop ended;
        # nothing about how the loop ran changes.
        try:
            from services.loop_facts import round_facts
            per_round = round_facts(state)
        except Exception:  # noqa: BLE001 - facts are a bonus, never a failure
            per_round = []
        if per_round:
            state = {**state, "outcome": {**(state.get("outcome") or {}), "rounds": per_round}}
        return state

    # Spec fields a caller (a campaign candidate) may pass through to the child.
    SPEC_PASSTHROUGH = ("sample_sec", "environment_note", "reviewer_provider",
                        "reviewer_model", "campaign_id", "candidate_id")

    @classmethod
    def spec_config(cls, steps, safety, criterion="steps_completed",
                    max_attempts=1, max_total_sec=None, cam_id="cam2",
                    channel="CH1", plan_id=None, name=None, profile_name=None, **extra):
        """The spec cfg run_spec proposes; also used to check a recipe early.

        ``max_total_sec=None`` lets the spec derive the budget from its steps
        (the old fixed 600 s default refused any spec with a long cool step).
        """
        cfg = {
            "name": name or "Protocol spec",
            "cam_id": cam_id, "channel": channel, "steps": steps,
            "safety": dict(safety or {}), "criterion": criterion,
            "max_attempts": int(max_attempts or 1),
            "max_total_sec": float(max_total_sec) if max_total_sec else None,
            "plan_id": plan_id, "profile_name": profile_name,
        }
        cfg.update({key: extra[key] for key in cls.SPEC_PASSTHROUGH
                    if extra.get(key) is not None})
        return cfg

    def run_spec(self, steps, safety, criterion="steps_completed",
                 max_attempts=1, max_total_sec=None, cam_id="cam2",
                 channel="CH1", plan_id=None, name=None, profile_name=None,
                 auto_approve=True, **extra):
        """Run the existing spec executor as a silent child run."""
        self._check_deadline()
        from automation.runs import service as runs

        cfg = self.spec_config(steps, safety, criterion, max_attempts, max_total_sec,
                               cam_id, channel, plan_id, name or f"Protocol {self.run_id}",
                               profile_name, **extra)
        cfg.update({"parent_run_id": self.run_id, "agent_silent": True,
                    "request_id": self._child_request("spec")})
        state = runs.propose_spec(cfg, ignore_run_id=self.run_id)
        if auto_approve:
            state = runs.approve(state["run_id"])
        return self._wait_child(state["run_id"], runs,
                                lambda: runs.cancel(state["run_id"]))

    def run_steady_state(self, cam_id="cam2", profile_name=None,
                         auto_approve=True):
        """Run the tested steady-state recipe as a silent child run."""
        self._check_deadline()
        from automation.runs import service as runs

        state = runs.propose_steady_state(
            cam_id, request_id=self._child_request("steady"),
            profile_name=profile_name, ignore_run_id=self.run_id,
            parent_run_id=self.run_id, agent_silent=True,
        )
        if auto_approve:
            state = runs.approve(state["run_id"])
        return self._wait_child(state["run_id"], runs,
                                lambda: runs.cancel(state["run_id"]))

    def _wait_child(self, child_id, runs, stop_child):
        deadline = time.monotonic() + 12 * 3600
        while time.monotonic() < deadline:
            self._check_deadline()
            if self.stop_requested():
                stop_child()
                raise ProtocolCancelled("protocol stopped by the operator")
            state = runs.get_run(child_id)
            if state.get("status") in ("succeeded", "incomplete", "cancelled",
                                       "interrupted", "failed"):
                return state
            time.sleep(1.0)
        stop_child()
        raise ProtocolError("child experiment did not finish within its budget")

    def expose_laser(self, device_id, power_w=None, duration_sec=1.0, wavelength_nm=None,
                     dry_run=False, **kwargs):
        """Expose for ``duration_sec`` and always end dark.

        Jasper: shutter closed -> power setpoint -> open -> wait -> close.
        808 nm module: on -> wait -> off (fixed power; ``power_w`` is ignored).
        ``dry_run=True`` only returns the plan.
        """
        self._check_deadline()
        resource = self._laser_resource(device_id)
        duration = float(duration_sec)
        if not 0 < duration <= 3600:
            raise ProtocolError("laser duration must be in (0, 3600] seconds")
        max_power = float(self.safety.get("max_laser_power_w", 30.0))
        power = None if power_w is None else float(power_w)
        if power is not None and not 0 <= power <= max_power:
            raise ProtocolError(f"laser power must be in [0, {max_power}] W")
        if resource == "laser:jasper":
            planned = "shutter_closed -> set_power -> open_shutter -> wait -> close_shutter"
        else:
            planned = "laser_on -> wait -> laser_off"
        plan = {"device_id": resource, "power_w": power, "duration_sec": duration,
                "wavelength_nm": wavelength_nm, "planned": planned}
        if dry_run:
            return {"dry_run": True, **plan}

        started = time.monotonic()
        if resource == "laser:jasper":
            self.ensure("shutter_closed")
            if power is not None:
                self.jasper_power(power)
            try:
                self.jasper_shutter("open")
                self.wait(duration)
            finally:
                from core.jasper_controller import jasper_ctrl
                jasper_ctrl.close_shutter()
                if "laser:jasper" in self.energized:
                    self.energized.remove("laser:jasper")
        else:
            try:
                self.laser(True)
                self.wait(duration)
            finally:
                from core.laser_controller import laser_ctrl
                laser_ctrl.turn_off()
                if "laser:808" in self.energized:
                    self.energized.remove("laser:808")
        return {"dry_run": False, **plan,
                "exposed_sec": round(time.monotonic() - started, 3)}

    def capture(self, camera_id, label=None):
        from core.video import get_video_manager

        frame = (get_video_manager().get_all_current_frames() or {}).get(camera_id)
        if frame is None:
            return {"camera_id": camera_id, "captured": False, "label": label}
        return {"camera_id": camera_id, "captured": True,
                "shape": list(frame.shape), "label": label}

    def wait(self, seconds):
        end = time.monotonic() + float(seconds)
        while time.monotonic() < end:
            self._check_deadline()
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))

    def checkpoint(self):
        while True:
            self._check_deadline()
            pause = self.control.get("pause") if self.control else None
            if pause is not None and pause.is_set():
                time.sleep(0.2)
                continue
            skip = self.control.get("skip") if self.control else None
            if skip is not None and skip.is_set():
                skip.clear()
                return {"skipped": True}
            return {"skipped": False}

    def variable(self, name, default=None):
        variables = (self.control or {}).get("variables") or {}
        return variables.get(str(name), default)

    def stop_requested(self):
        return self.cancel_event is not None and self.cancel_event.is_set()

    def record(self, entry):
        # Observations are persisted with the run at completion.
        return None

    # ---- lab notebook ---------------------------------------------------
    def notes_search(self, **filters):
        from services import lab_notes  # noqa: PLC0415

        try:
            return lab_notes.search(**filters)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"lab.notes.search: {exc}") from exc

    def notes_add(self, **fields):
        from services import lab_notes  # noqa: PLC0415

        fields.setdefault("run_id", self.run_id)
        fields.setdefault("campaign_id", self.campaign_id)
        fields.setdefault("session_id", self.session_id)
        try:
            return lab_notes.add(source="protocol", **fields)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(f"lab.notes.add: {exc}") from exc

    def summary(self):
        return {"devices": self.declared_devices, "safety": self.safety}

    # ---- metrics --------------------------------------------------------
    @staticmethod
    def _data_quality(result):
        quality = 1.0
        if result.get("target_reached_final") is False:
            quality -= 0.4
        if result.get("target_held") is False:
            quality -= 0.3
        if result.get("power_cap_saturated"):
            quality -= 0.2
        candidate = result.get("profile_candidate") or {}
        if candidate.get("reliable") is False:
            quality -= 0.2
        return round(max(0.0, min(1.0, quality)), 3)

    def _record_quality(self, reading):
        return reading
