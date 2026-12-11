import pytest

from automation import design_service
from automation.design_service import DesignError, design_campaign


def _fake_estimator(target_c, ramp_sec=100.0, max_power_w=16.0, **kwargs):
    ambient = 25.0
    k = 0.3
    max_steady = ambient + float(max_power_w) / k
    hold_power = k * max(0.0, float(target_c) - ambient)
    return {"profiles": [{
        "estimated_final_c": min(float(target_c), max_steady),
        "max_steady_c_at_max_power": max_steady,
        "estimated_peak_power_w": hold_power + 1.0,
        "feasible": max_power_w >= hold_power and max_steady >= target_c,
        "warnings": [],
    }]}


def _thermal_request(**overrides):
    request = {
        "process_kind": "thermal_spec",
        "objective": {"metric": "final_temp_c", "direction": "maximize"},
        "constraints": [{"metric": "final_temp_c", "op": "<=", "value": 75}],
        "template": {
            "cam_id": "cam2", "plan_id": "plan_1",
            "safety": {"max_power_w": 16, "max_temp_c": 90},
        },
        "budget": {"max_runs": 12},
    }
    request.update(overrides)
    return request


def test_thermal_design_derives_a_feasible_target_range(monkeypatch):
    from automation import controller
    monkeypatch.setattr(controller, "estimate_temperature_plan", _fake_estimator)

    result = design_campaign(_thermal_request())
    manifest = result.manifest

    assert manifest["template"]["kind"] == "thermal_spec"
    assert [variable["name"] for variable in manifest["variables"]] == ["target_c"]
    target = manifest["variables"][0]
    assert target["lower"] == pytest.approx(30.0)
    assert target["upper"] == pytest.approx(75.0)
    assert manifest["budget"]["max_runs"] == 12
    assert "optimizer" not in manifest
    assert manifest["template"]["safety"] == {"max_power_w": 16.0, "max_temp_c": 90.0}
    assert {"set_output", "capture_frame"} <= set(manifest["template"]["required_capabilities"])
    assert result.samples["feasible"] > 0
    assert any("plant-model scan" in line for line in result.rationale)


def test_thermal_design_searches_power_only_when_the_objective_needs_it(monkeypatch):
    from automation import controller
    monkeypatch.setattr(controller, "estimate_temperature_plan", _fake_estimator)

    result = design_campaign(_thermal_request(
        objective={"metric": "mean_power_w", "direction": "minimize"},
        constraints=[{"metric": "final_temp_c", "op": ">=", "value": 60}],
    ))
    names = [variable["name"] for variable in result.manifest["variables"]]
    assert names == ["target_c", "max_power_w"]
    power = result.manifest["variables"][1]
    assert power["lower"] >= 10.4  # hold power at 60 °C is 10.5 W
    assert "optimizer" not in result.manifest


def test_thermal_design_refuses_an_infeasible_envelope(monkeypatch):
    from automation import controller
    monkeypatch.setattr(controller, "estimate_temperature_plan", _fake_estimator)

    with pytest.raises(DesignError, match="no feasible thermal region"):
        design_campaign(_thermal_request(
            constraints=[{"metric": "final_temp_c", "op": ">=", "value": 70}],
            template={"cam_id": "cam2", "plan_id": "plan_1",
                      "safety": {"max_power_w": 5, "max_temp_c": 90}},
        ))


def test_thermal_design_requires_safety_and_a_plan():
    with pytest.raises(DesignError, match="max_power_w"):
        design_campaign(_thermal_request(template={"cam_id": "cam2", "plan_id": "plan_1"}))
    with pytest.raises(DesignError, match="cam_id"):
        design_campaign(_thermal_request(
            template={"plan_id": "plan_1", "safety": {"max_power_w": 16}},
        ))


def test_variable_constraints_narrow_the_domain(monkeypatch):
    from automation import controller
    monkeypatch.setattr(controller, "estimate_temperature_plan", _fake_estimator)
    result = design_campaign(_thermal_request(
        constraints=[{"variable": "target_c", "op": ">=", "value": 50},
                     {"variable": "target_c", "op": "<=", "value": 60}],
    ))
    target = result.manifest["variables"][0]
    assert target["lower"] == pytest.approx(50.0)
    assert target["upper"] == pytest.approx(60.0)


def test_unknown_process_has_no_design_rules():
    with pytest.raises(DesignError, match="no design rules"):
        design_campaign({
            "template": {"kind": "plasma_etch", "cam_id": "cam1", "plan_id": "p"},
            "objective": {"metric": "final_temp_c"},
        })


def test_designers_are_described():
    kinds = {item["kind"] for item in design_service.describe_designers()}
    assert kinds == {"thermal_spec"}
