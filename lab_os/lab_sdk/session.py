"""The ``lab`` object exposed to protocol code."""

import time

from lab_sdk.errors import ProtocolCancelled, ProtocolError
from lab_sdk.evidence import summarize

SCIENCE_FIELDS = {
    "question", "hypothesis", "expected", "observed", "uncertainty",
    "decision", "next", "notes",
}


class LabNotes:
    """``lab.notes``: search and add entries in the lab notebook."""

    def __init__(self, provider):
        self.provider = provider

    def search(self, q=None, tags=None, since=None, until=None, run_id=None,
               campaign_id=None, limit=20):
        """Newest first; ``q`` matches words in any text field, ``tags`` must all match."""
        if not hasattr(self.provider, "notes_search"):
            raise ProtocolError("lab.notes is not available in this runner")
        return self.provider.notes_search(
            q=q, tags=tags, since=since, until=until, run_id=run_id,
            campaign_id=campaign_id, limit=limit)

    def add(self, **fields):
        """Fields: title, hypothesis, expected, observed, conclusion, failure_reason,
        confidence (0-1), tags, data. The note is linked to this run."""
        if not hasattr(self.provider, "notes_add"):
            raise ProtocolError("lab.notes is not available in this runner")
        return self.provider.notes_add(**fields)


class LabSession:
    def __init__(self, provider):
        self.provider = provider
        self.notes = LabNotes(provider)
        self.observations = []
        self.reads = []
        self.science_record = {}
        # Run ids this protocol produced (controller runs and child runs), so the
        # durable record can link back to the concrete batch that owns the data.
        self.linked_runs = []

    def _link(self, kind, result):
        if isinstance(result, dict) and result.get("run_id"):
            entry = {"kind": kind, "run_id": str(result["run_id"])}
            if entry not in self.linked_runs:
                self.linked_runs.append(entry)

    def read(self, capability, **kwargs):
        value = self.provider.read(capability, **kwargs)
        self.reads.append({"capability": capability, **kwargs})
        return value

    def ensure(self, condition, **kwargs):
        return self.provider.ensure(condition, **kwargs)

    def wait(self, seconds):
        seconds = float(seconds)
        if seconds < 0 or seconds > 86400:
            raise ProtocolError("wait must be between 0 and 86400 seconds")
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            state = self.checkpoint()
            if state.get("skipped"):
                return {"waited_sec": seconds, "skipped": True}
            self.provider.wait(min(0.5, max(0.0, end - time.monotonic())))
        return {"waited_sec": seconds, "skipped": False}

    def wait_until(self, predicate, timeout_sec=600, poll_sec=1.0):
        timeout_sec = float(timeout_sec)
        poll_sec = max(0.1, min(30.0, float(poll_sec)))
        deadline = time.monotonic() + max(0.0, timeout_sec)
        while time.monotonic() <= deadline:
            state = self.checkpoint()
            if state.get("skipped"):
                return {"reached": False, "value": None, "skipped": True}
            value = predicate()
            if value:
                return {"reached": True, "value": value, "skipped": False}
            self.provider.wait(poll_sec)
        return {"reached": False, "value": None, "skipped": False}

    def record(self, name, value, unit=None, uncertainty=None, **meta):
        entry = {"name": str(name), "value": value}
        if unit is not None:
            entry["unit"] = str(unit)
        if uncertainty is not None:
            entry["uncertainty"] = uncertainty
        if meta:
            entry["meta"] = meta
        self.observations.append(entry)
        self.provider.record(entry)
        return entry

    def controlled_heat(self, **kwargs):
        result = self.provider.controlled_heat(**kwargs)
        self.observations.append({"name": "controlled_heat", "value": result})
        self.provider.record(self.observations[-1])
        self._link("target", result)
        return result

    def calibrate(self, **kwargs):
        """Fixed low-power calibration step; returns the fitted profile candidate."""
        result = self.provider.calibrate(**kwargs)
        self.observations.append({"name": "calibrate", "value": result})
        self.provider.record(self.observations[-1])
        self._link("calibration", result)
        return result

    def _child_result(self, kind, result):
        """Record the child run, then fail the protocol if the child was stopped.

        A cancelled, failed or interrupted child must not leave the parent
        protocol marked as a success. ``incomplete`` is a scientific outcome
        (the run executed but missed its criterion), so it is returned normally.
        """
        self.observations.append({"name": kind, "value": result})
        self.provider.record(self.observations[-1])
        self._link(kind[4:] if kind.startswith("run_") else kind, result)
        state = result if isinstance(result, dict) else {}
        if state.get("status") in ("cancelled", "failed", "interrupted"):
            child = state.get("run_id") or "child run"
            reason = state.get("reason") or state.get("status")
            raise ProtocolError(f"{child} ended {state.get('status')}: {reason}")
        return result

    def run_loop(self, **kwargs):
        return self._child_result("run_loop", self.provider.run_loop(**kwargs))

    def run_spec(self, **kwargs):
        return self._child_result("run_spec", self.provider.run_spec(**kwargs))

    def run_steady_state(self, **kwargs):
        return self._child_result("run_steady_state", self.provider.run_steady_state(**kwargs))

    def expose_laser(self, **kwargs):
        result = self.provider.expose_laser(**kwargs)
        self.observations.append({"name": "expose_laser", "value": result})
        self.provider.record(self.observations[-1])
        return result

    def _act(self, name, result):
        self.observations.append({"name": name, "value": result})
        self.provider.record(self.observations[-1])
        return result

    def set_output(self, channel="CH1", voltage=0.0, current=0.0, on=True):
        """Open-loop DC output (leased, inside the safety envelope)."""
        return self._act("set_output", self.provider.set_output(
            channel=channel, voltage=voltage, current=current, on=on))

    def all_off(self):
        """Every DC output off, 808 off, Jasper shutter closed."""
        return self._act("all_off", self.provider.all_off())

    def laser(self, on):
        """Switch the 808 nm module on or off."""
        return self._act("laser", self.provider.laser(bool(on)))

    def jasper_shutter(self, state):
        """Open or close the Jasper shutter ('open' / 'close')."""
        return self._act("jasper_shutter", self.provider.jasper_shutter(state))

    def jasper_power(self, power_w):
        """Set the Jasper power setpoint (shutter must be closed)."""
        return self._act("jasper_power", self.provider.jasper_power(power_w))

    def devices(self):
        """Registered devices (id, kind, capabilities)."""
        return self.provider.devices()

    def capture(self, camera_id, label=None):
        result = self.provider.capture(camera_id, label=label)
        self.observations.append({"name": "capture", "value": result})
        self.provider.record(self.observations[-1])
        return result

    def stop_requested(self):
        return self.provider.stop_requested()

    def checkpoint(self):
        return self.provider.checkpoint()

    def variable(self, name, default=None):
        return self.provider.variable(name, default)

    def science(self, **fields):
        for key, value in fields.items():
            if key in SCIENCE_FIELDS and value is not None:
                self.science_record[key] = value
        self.observations.append({"name": "science", "value": dict(self.science_record)})
        return {"science": dict(self.science_record)}

    def decide(self, action, reason, confidence=None):
        decision = {"action": str(action), "reason": str(reason)}
        if confidence is not None:
            decision["confidence"] = confidence
        return self.science(decision=decision)

    def evidence(self, values, target=None, tolerance=None, min_repeats=1):
        summary = summarize(values, target=target, tolerance=tolerance,
                            min_repeats=min_repeats)
        self.observations.append({"name": "evidence", "value": summary})
        self.provider.record(self.observations[-1])
        return summary

    def result(self):
        return {
            "observations": list(self.observations),
            "science": dict(self.science_record),
            "runs": list(self.linked_runs),
            "provider": self.provider.summary() if hasattr(self.provider, "summary") else {},
        }


__all__ = ["LabNotes", "LabSession", "ProtocolCancelled", "ProtocolError"]
