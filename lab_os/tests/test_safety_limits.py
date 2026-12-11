"""One source for each safety limit: what a card shows is what runs, and the
controller, the device layer and the thermal guard share one ceiling."""

import json
from pathlib import Path
from types import SimpleNamespace

from automation.control import runtime as control_runtime
from automation.runs import executor
from devices import envelope
from services import thermal_guard


def _config(monkeypatch, values):
    def get(key, default=None):
        return values.get(key, default)
    monkeypatch.setattr(envelope, "get_config", get)
    monkeypatch.setattr(thermal_guard, "get_config", get)


def test_controller_caps_follow_the_configured_envelope(monkeypatch):
    monkeypatch.setattr(control_runtime, "power_ctrl", SimpleNamespace(active="mp711057"))
    _config(monkeypatch, {})
    assert control_runtime.device_safety_limits() == {
        "max_temp_c": 100.0, "max_voltage_v": 30.0, "max_current_a": 10.0, "max_power_w": 300.0}

    _config(monkeypatch, {"safety_max_temp_c": 80, "safety_max_power_w": 50})
    limits = control_runtime.device_safety_limits()
    assert limits["max_temp_c"] == 80.0 == thermal_guard.limit_c()
    assert limits["max_power_w"] == 50.0


def test_steady_state_runs_with_the_limits_its_card_shows():
    path = Path(executor.__file__).resolve().parents[1] / "templates" / "steady_state.json"
    template = json.loads(path.read_text(encoding="utf-8"))
    assert not {"cutoff_temp_c", "drive_limit_w"} & set(template)
    plan = {key: template[key] for key in (
        "max_power_w", "trip_power_w", "max_temp_c", "cam_id", "channel", "target_c",
        "voltage_limit_v", "current_limit_a", "baseline_sec", "ramp_sec", "hold_sec",
        "cool_sec", "sample_sec")}
    # Unchanged from the tested recipe: 1.85 W drive cap, 6 W power trip, 48 °C cutoff.
    assert (plan["max_power_w"], plan["trip_power_w"], plan["max_temp_c"]) == (1.85, 6, 48)
    safety = executor._spec(plan)["safety"]
    assert safety["max_power_w"] == plan["max_power_w"]
    assert safety["max_temp_c"] == plan["max_temp_c"]
