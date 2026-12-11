import datetime

from automation import loop_plan


def test_triggered_and_stability():
    assert loop_plan.triggered([40.0, 50.0], 50, "above")
    assert not loop_plan.triggered([40.0, 49.0], 50, "above")
    assert loop_plan.triggered([40.0, 30.0], 30, "below")
    assert loop_plan.triggered([], 30, "below") is False
    assert loop_plan.temp_stable([40.0, 40.1, 40.2])
    assert not loop_plan.temp_stable([40.0, 40.1])
    assert not loop_plan.temp_stable([40.0, 40.1, 41.0])


def test_conditions_use_injected_clock():
    now = datetime.datetime(2026, 12, 6, 12, 0, 0)
    assert loop_plan.cond_met({"start_at": "11:59"}, [], 0, now=now)
    assert not loop_plan.cond_met({"start_at": "12:01"}, [], 0, now=now)
    assert loop_plan.cond_met({"temp_above": 49}, [50], 0)
    assert loop_plan.cond_met({"rest_after_prev_sec": 10}, [], 10)
    assert not loop_plan.cond_met({"duration_sec": 10}, [], 9)
    assert loop_plan.cond_met({"immediate": True}, [], 0)


def test_phase_done_and_phase_sec():
    assert loop_plan.phase_done({"mode": "time", "duration_sec": 5}, 5, [], "above")
    assert not loop_plan.phase_done({"mode": "time", "duration_sec": 5}, 4, [], "above")
    temp_phase = {"mode": "temp", "target": 50, "max_sec": 60}
    assert loop_plan.phase_done(temp_phase, 10, [51], "above")
    assert loop_plan.phase_done(temp_phase, 60, [20], "above")
    assert not loop_plan.phase_done(temp_phase, 10, [20], "above")
    assert loop_plan.phase_sec({"duration_sec": 5, "max_sec": 9}) == 5
    assert loop_plan.phase_sec({"max_sec": 9}) == 9
    assert loop_plan.phase_sec(None) == 0


def test_normalize_flat_rounds_inherits_shared_fields_and_expands():
    plan = loop_plan.normalize_loop_plan({
        "plan_id": "plan_1",
        "hardware": "dc",
        "heat_sec": 60,
        "cool_sec": 30,
        "cam": "cam2",
        "start_below": 40,
        "num_rounds": 2,
        "rounds": [{"cam": "cam2", "heat_sec": 60, "cool_sec": 30}],
    })
    assert plan["hardware"] == "dc"
    assert len(plan["rounds"]) == 2
    for round_cfg in plan["rounds"]:
        assert round_cfg["heat"] == {"mode": "time", "duration_sec": 60}
        assert round_cfg["cool"] == {"mode": "time", "duration_sec": 30}
        assert round_cfg["cam"] == "cam2"
    assert loop_plan.validate_loop_plan(plan) == []


def test_normalize_start_fields_apply_only_to_later_rounds():
    plan = loop_plan.normalize_loop_plan({
        "plan_id": "plan_1",
        "start_below": 40,
        "rounds": [
            {"cam": "cam1", "heat_sec": 10, "cool_sec": 5},
            {"cam": "cam1", "heat_sec": 10, "cool_sec": 5},
        ],
    })
    assert "start_condition" not in plan["rounds"][0]
    assert plan["rounds"][1]["start_condition"] == {"temp_below": 40}


def test_normalize_is_idempotent_for_structured_plans():
    structured = {
        "plan_id": "plan_1",
        "hardware": "dc",
        "rounds": [{
            "cam": "cam2",
            "heat": {"mode": "temp", "target": 60, "max_sec": 300},
            "cool": {"mode": "time", "duration_sec": 60},
            "start_condition": {"temp_below": 35},
        }],
    }
    first = loop_plan.normalize_loop_plan(structured)
    second = loop_plan.normalize_loop_plan(first)
    assert first == second


def test_validate_reports_the_same_structural_errors():
    errors = loop_plan.validate_loop_plan({"rounds": [
        {"heat": {"mode": "time", "duration_sec": 5}, "cool": None,
         "stop_condition": {"duration_sec": 5}},
        {"cam": "cam1"},
    ]})
    assert any("cool is missing" in error for error in errors)
    assert any("stop_* is vlm-only" in error for error in errors)
    assert any("no heat/cool and no stop_condition" in error for error in errors)
