"""The step engine on a simulated heater plate (lagged reading, fake clock).

Target runs and specs share ``automation.control.engine``. These tests drive
whole runs through it: a target run keeps its report and CSV format, and a
spec gets the same safety stops as a target run.
"""

import csv
import glob
import json
import types
from unittest.mock import Mock

import pytest

from automation import controller
from automation.control import profiles as control_profiles
from automation.control import runtime as control_runtime


class Plate:
    """Lumped heater plate; the camera sees it ``lag`` seconds late."""

    def __init__(self, ambient=27.7, c=10.0, k=0.29, r=27.5, lag=4.0, frozen_at=None,
                 dead_supply=False, reading=None):
        self.t = 0.0
        self.temp = ambient
        self.ambient = ambient
        self.c, self.k, self.r, self.lag = c, k, r, lag
        self.current = 0.0
        self.history = [(0.0, ambient)]
        self.frozen_at = frozen_at
        self.dead_supply = dead_supply
        self.reading = reading

    def advance(self, dt):
        steps = max(1, int(dt / 0.05))
        h = dt / steps
        for _ in range(steps):
            power = 0.0 if self.dead_supply else self.current ** 2 * self.r
            self.temp += h * (power - self.k * (self.temp - self.ambient)) / self.c
            self.t += h
            self.history.append((self.t, self.temp))

    def measured(self):
        if self.reading is not None:
            return self.reading
        value = self.ambient
        for t, v in self.history:
            if t > self.t - self.lag:
                break
            value = v
        if self.frozen_at is not None and value >= self.frozen_at:
            return self.frozen_at
        return round(value, 1)


@pytest.fixture()
def plate(monkeypatch, tmp_path):
    def make(**kwargs):
        p = Plate(**kwargs)

        class Clock:
            def is_set(self):
                return False

            def wait(self, timeout=None):
                if timeout:
                    p.advance(timeout)
                return False

        def read_temp(*_args, **_kwargs):
            p.advance(0.9)  # one VLM read
            return p.measured()

        def read_power(_channel):
            p.advance(0.05)
            if p.dead_supply:
                return 0.0, 0.0, True
            return p.current * p.r, p.current, p.current > 0

        def energize(_channel, _voltage, current):
            p.current = current
            return True

        psu = Mock()
        psu.is_connected.return_value = True
        psu.write_channel_params.side_effect = (
            lambda _ch, _v, current, on: setattr(p, "current", current if on else 0.0))
        client = Mock()
        client.start_monitor.return_value = {"plan_name": "p", "plan_id": "p1", "batch_id": "b"}
        now = lambda: 1000.0 + p.t  # noqa: E731
        monkeypatch.setattr(control_runtime, "time",
                            types.SimpleNamespace(time=now, monotonic=now, sleep=p.advance))
        monkeypatch.setattr(control_runtime, "_stop_event", Clock())
        monkeypatch.setattr(control_runtime, "_read_temp", read_temp)
        monkeypatch.setattr(control_runtime, "_read_power", read_power)
        monkeypatch.setattr(control_runtime, "_energize", energize)
        monkeypatch.setattr(control_runtime, "power_ctrl", psu)
        monkeypatch.setattr(control_runtime, "lab_os_client", client)
        monkeypatch.setattr(control_runtime, "get_video_manager", lambda: Mock())
        monkeypatch.setattr(control_runtime, "broadcast_event", lambda *a, **k: None)
        monkeypatch.setattr(control_runtime, "DATA_DIR", str(tmp_path))
        monkeypatch.setattr(control_runtime, "_state", controller.get_status())
        monkeypatch.setattr(control_runtime, "_last_result", {})
        monkeypatch.setattr(control_profiles, "_append_run_history", lambda row: None)
        monkeypatch.setattr(control_profiles, "_load_profiles", lambda: {})
        return p

    return make


def _base(**over):
    cfg = {
        "channel": "CH1", "cam_id": "cam2", "max_temp_c": 60.0, "max_current_a": 3.0,
        "max_voltage_v": 30.0, "max_power_w": 15.0, "sample_interval_sec": 2.0,
        "sample_sec": 2.0, "ambient": 27.7, "probe_r": 27.564, "plan_id": "p1",
        "profile_name": "live50", "known_profile": "live50",
        "warm_model": {"name": "live50", "c_thermal_j_per_k": 10.11,
                       "k_loss_w_per_k": 0.301, "fit_r2": 0.989, "ambient_c": 27.7},
        "request_started_at": "2026-01-01T00:00:00",
        "control_tuning": controller._resolve_control_tuning("smooth"),
    }
    cfg.update(over)
    return cfg


def _saved(tmp_path):
    with open(glob.glob(str(tmp_path / "*" / "summary.json"))[0], encoding="utf-8") as f:
        summary = json.load(f)
    with open(summary["csv"], encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return summary, rows


def test_target_run_reaches_and_holds_on_the_engine(plate, tmp_path):
    plate()
    controller._run(_base(target_c=40.0, ramp_sec=30.0, hold_sec=30.0, cool_sec=0.0))
    summary, rows = _saved(tmp_path)

    assert summary["stop_reason"] == "completed"
    assert summary["target_reached"] is True
    # 4 s camera lag: a small overshoot, then the hold stays inside +/-2 °C.
    assert summary["overshoot_c"] < 2.0
    assert summary["hold_max_deviation_c"] <= 2.0
    # The target report and CSV format are unchanged by the engine.
    assert list(rows[0].keys())[:4] == ["timestamp", "elapsed_s", "phase", "temp_set_c"]
    assert {row["phase"] for row in rows} == {"ramp", "hold"}
    for key in ("profile_candidate", "plan_estimate", "model_divergence_max_c",
                "time_at_or_above_target_sec", "closest_to_target_temp_c"):
        assert key in summary


def test_target_run_passive_cooling_takes_no_control_samples(plate, tmp_path):
    plate()
    controller._run(_base(target_c=40.0, ramp_sec=20.0, hold_sec=0.0, cool_sec=20.0))
    summary, rows = _saved(tmp_path)

    assert summary["stop_reason"] == "completed"
    assert summary["cooling_actual_sec"] == pytest.approx(20.0, abs=0.5)
    assert {row["phase"] for row in rows} == {"ramp"}


def _spec(steps, **over):
    return _base(name="spec", steps=steps, model_ambient=27.7, heat_sec=60.0, **over)


def test_spec_stops_when_the_supply_does_not_deliver_power(plate, tmp_path):
    plate(dead_supply=True)
    controller._run_spec(_spec([{"type": "hold_temp", "title": "h", "target_c": 40.0,
                                 "until": {"max_sec": 30.0}}]))
    summary, _rows = _saved(tmp_path)
    assert summary["stop_reason"] == "DC supply not delivering power; check PSU output/connection"


def test_spec_stops_on_a_frozen_reading(plate, tmp_path):
    plate(frozen_at=33.0)
    controller._run_spec(_spec([{"type": "ramp_temp", "title": "r", "target_c": 55.0,
                                 "duration_sec": 40.0, "until": {"max_sec": 60.0}}]))
    summary, rows = _saved(tmp_path)
    assert summary["stop_reason"] == "temperature reading frozen at 33.0 °C while heating"
    assert summary["stop_temp_c"] == 33.0
    assert float(rows[-1]["i_set"]) == 0.0


def test_spec_stops_on_a_sustained_overshoot(plate, tmp_path):
    plate(reading=46.0)
    controller._run_spec(_spec([{"type": "hold_temp", "title": "h", "target_c": 40.0,
                                 "until": {"max_sec": 30.0}}]))
    summary, _rows = _saved(tmp_path)
    assert summary["stop_reason"] == "overshoot: 46.0 °C exceeds target+5 °C"


def test_spec_cuts_power_above_target_plus_five(plate, tmp_path):
    """One reading above target + 5 °C cuts output even before the stop."""
    p = plate()
    readings = iter([30.0, 46.0])
    p.measured = lambda: next(readings, 30.0)
    commands = []
    original = control_runtime._energize

    def spy(channel, voltage, current):
        commands.append(current)
        return original(channel, voltage, current)

    control_runtime._energize = spy
    controller._run_spec(_spec([{"type": "hold_temp", "title": "h", "target_c": 40.0,
                                 "until": {"max_sec": 4.0}}]))
    _summary, rows = _saved(tmp_path)
    assert float(rows[1]["temp_raw_c"]) == 46.0
    assert float(rows[1]["i_set"]) == 0.0
