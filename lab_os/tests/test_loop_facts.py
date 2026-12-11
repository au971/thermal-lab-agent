"""Per-round loop facts come from stored telemetry, after the loop ended."""

import pytest

import database
from automation.recipes import compile_recipe, preflight
from models import TelemetryDataDB
from services.loop_facts import round_facts


def _row(batch, elapsed, temp, volts, amps, at):
    return TelemetryDataDB(plan_id="plan_1", run_timestamp=batch, current_time="00:00:00",
                           elapsed_sec=elapsed, voltage=volts, current=amps, t2=temp,
                           start_mode="DC", heat_sec=180, cool_sec=600, sample_sec=10,
                           created_at=at)


def test_round_facts_split_rounds_by_batch_and_mark_the_heat_phase():
    with database.SessionLocal() as db:
        db.add_all([
            # Round 1 reaches 50 °C at 30 s, heats until 40 s, cools to 35.
            _row("20261210_004439", 0, 33.6, 14.0, 0.52, "2026-12-10T00:44:43.000+00:00"),
            _row("20261210_004439", 30, 50.2, 14.0, 0.52, "2026-12-10T00:45:13.000+00:00"),
            _row("20261210_004439", 40, 51.4, 14.0, 0.52, "2026-12-10T00:45:23.000+00:00"),
            _row("20261210_004439", 200, 34.9, 0.0, 0.0, "2026-12-10T00:48:03.000+00:00"),
            # Round 2 at 5 V / 1 A default never gets there.
            _row("20261210_004851", 0, 34.8, 5.0, 0.18, "2026-12-10T00:48:54.000+00:00"),
            _row("20261210_004851", 180, 36.8, 5.0, 0.18, "2026-12-10T00:51:54.000+00:00"),
            _row("20261210_004851", 200, 35.1, 0.0, 0.0, "2026-12-10T00:52:14.000+00:00"),
            # Another run on the same plan, later: not this loop's.
            _row("20261210_010000", 0, 30.0, 14.0, 0.5, "2026-12-10T01:00:00.000+00:00"),
        ])
        db.commit()
    heat = {"mode": "temp", "target": 50, "max_sec": 180}
    state = {"created_at": "2026-12-10T00:44:39.000+00:00", "updated_at": "2026-12-10T00:52:15.000+00:00",
             "plan": {"plan_id": "plan_1", "rounds": [
                 {"cam": "cam2", "heat": heat, "cool": {"mode": "temp", "target": 35, "max_sec": 600}},
                 {"cam": "cam2", "heat": heat}]}}
    first, second = round_facts(state)
    assert first == {
        "round": 1, "batch_id": "20261210_004439", "started_at": "2026-12-10T00:44:43.000+00:00",
        "samples": 4, "start_temp_c": 33.6, "peak_temp_c": 51.4, "peak_at_sec": 40.0,
        "end_temp_c": 34.9, "duration_sec": 200.0, "heat_sec": 40.0, "mean_heat_power_w": 7.28,
        "heat_target_c": 50.0, "heat_target_reached_at_sec": 30.0, "cool_target_c": 35.0,
    }
    assert second["mean_heat_power_w"] == 0.9 and second["heat_sec"] == 180.0
    assert "heat_target_reached_at_sec" not in second  # a fact: never reached
    assert round_facts({"plan": {}}) == []


def test_a_dc_loop_that_heats_must_state_its_supply_setting():
    rounds = [{"cam": "cam2", "heat_to": 50, "cool_to": 35}]
    with pytest.raises(ValueError, match="5 V / 1 A"):
        preflight({"shape": "loop", "params": {"rounds": rounds, "hardware": "dc"}})
    preflight({"shape": "loop", "params": {"rounds": rounds, "hardware": "dc", "voltage": 14, "current": 0.8}})
    preflight({"shape": "loop", "params": {"rounds": rounds, "hardware": "vlm_only"}})
    preflight({"shape": "loop", "params": {"rounds": [{"cam": "cam2", "cool_sec": 60}], "hardware": "dc"}})
    with pytest.raises(ValueError, match="needs voltage and current"):
        preflight({"shape": "timed", "params": {"heat_sec": 60, "start_mode": "Start with DC"}})
    # The timed shape now forwards the supply setting it was given.
    source = compile_recipe({"shape": "timed", "params": {
        "heat_sec": 60, "start_mode": "Start with DC", "voltage": 14, "current": 0.8}})
    assert "voltage=14" in source and "current=0.8" in source
