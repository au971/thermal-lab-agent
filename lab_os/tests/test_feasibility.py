import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401
from automation import campaign_runner, campaigns, feasibility
from campaign_helpers import agent_step


@pytest.fixture
def campaign_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'campaigns.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(campaigns, "SessionLocal", Session)
    yield Session
    engine.dispose()


def manifest():
    return {
        "objective": {"metric": "final_temp_c", "direction": "maximize"},
        "variables": [{"name": "target_c", "type": "float", "lower": 60, "upper": 80, "points": 3}],
        "constraints": [{"metric": "final_temp_c", "op": ">=", "value": 68}],
        "budget": {"max_runs": 1},
        "template": {"kind": "thermal_spec", "cam_id": "cam2", "plan_id": "p1",
                     "profile_name": "plate_r28", "safety": {"max_power_w": 16}},
        "autonomy": {"approval": "campaign"},
    }


def test_feasibility_uses_the_plant_estimator(monkeypatch):
    calls = []

    def estimate(target_c, **kwargs):
        calls.append((target_c, kwargs))
        return {"profiles": [{"estimated_final_c": 70.0, "max_steady_c_at_max_power": 75.0,
                              "estimated_peak_power_w": 15.0, "feasible": True, "warnings": []}]}

    monkeypatch.setattr(feasibility, "thermal_feasibility", feasibility.thermal_feasibility)
    from automation import controller
    monkeypatch.setattr(controller, "estimate_temperature_plan", estimate)

    result = feasibility.thermal_feasibility(
        manifest(), {"parameters": {"target_c": 70, "max_power_w": 16, "ramp_sec": 90}}
    )
    assert result.status == "feasible"
    assert result.predicted["final_temp_c"] == 70.0
    assert calls


def test_feasibility_rejects_unreachable_target_and_failed_constraint(monkeypatch):
    from automation import controller

    monkeypatch.setattr(controller, "estimate_temperature_plan", lambda *a, **k: {
        "profiles": [{"estimated_final_c": 66.0, "max_steady_c_at_max_power": 66.0,
                      "estimated_peak_power_w": 12.0, "feasible": False,
                      "warnings": ["max steady temperature is below target"]}],
    })
    result = feasibility.thermal_feasibility(
        manifest(), {"parameters": {"target_c": 72, "max_power_w": 12, "ramp_sec": 72}}
    )
    assert result.status == "infeasible"
    assert "below target" in result.reasons[0]

    monkeypatch.setattr(controller, "estimate_temperature_plan", lambda *a, **k: {
        "profiles": [{"estimated_final_c": 67.0, "max_steady_c_at_max_power": 75.0,
                      "estimated_peak_power_w": 15.0, "feasible": True, "warnings": []}],
    })
    result = feasibility.thermal_feasibility(
        manifest(), {"parameters": {"target_c": 70, "max_power_w": 16, "ramp_sec": 90}}
    )
    assert result.status == "infeasible"
    assert "violates" in result.reasons[0]


def test_queue_skips_infeasible_candidate_without_a_run(campaign_db, monkeypatch):
    campaign_id = campaigns.create_campaign("Feasibility", manifest())["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)

    class FakeRuns:
        def __init__(self):
            self.configs = []

        def get_latest_run(self):
            return None

        def propose_spec(self, cfg):
            self.configs.append(cfg)
            raise AssertionError("infeasible candidate must not compile or start")

    fake = FakeRuns()
    monkeypatch.setattr(campaign_runner, "_runs", lambda: fake)

    from services import observation_service
    monkeypatch.setattr(observation_service, "preflight", lambda cam_id: {"overall": "ok", "reasons": []})
    monkeypatch.setattr(feasibility, "check", lambda m, c: feasibility.FeasibilityResult(
        "infeasible", {"final_temp_c": 66.0}, ["below target"]))

    assert agent_step(campaign_id)["action"] == "submitted"
    skipped = campaign_runner.step_campaign(campaign_id)
    assert skipped["action"] == "skipped"
    candidate = campaigns.get_campaign(campaign_id)["candidates"][0]
    assert candidate["status"] == "skipped"
    assert candidate["observation"]["failure_class"] == "infeasible_preflight"
    assert fake.configs == []
    assert campaigns.get_campaign(campaign_id)["counters"]["runs_started"] == 0
    assert campaigns.campaign_report(campaign_id)["budget"]["skipped_proposals"] == 1

    # The skipped proposal did not consume the one-run budget.
    assert agent_step(campaign_id)["action"] == "submitted"


def test_all_infeasible_proposals_hand_the_search_back_to_the_agent(campaign_db, monkeypatch):
    design = manifest()
    design["budget"] = {"max_runs": 1, "max_infeasible": 2}
    campaign_id = campaigns.create_campaign("No feasible region", design)["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)

    class FakeRuns:
        def get_latest_run(self):
            return None

        def propose_spec(self, cfg):
            raise AssertionError("infeasible candidate must not start")

    monkeypatch.setattr(campaign_runner, "_runs", lambda: FakeRuns())
    from services import observation_service
    monkeypatch.setattr(observation_service, "preflight", lambda cam_id: {"overall": "ok", "reasons": []})
    monkeypatch.setattr(feasibility, "check", lambda m, c: feasibility.FeasibilityResult(
        "infeasible", {"final_temp_c": 60.0}, ["target unreachable"]))

    assert agent_step(campaign_id)["action"] == "submitted"
    assert campaign_runner.step_campaign(campaign_id)["action"] == "skipped"
    assert agent_step(campaign_id)["action"] == "submitted"
    assert campaign_runner.step_campaign(campaign_id)["action"] == "skipped"
    paused = campaign_runner.step_campaign(campaign_id)
    assert paused["action"] == "awaiting_agent_replan"

    # The campaign pauses with the evidence; the agent stops or replaces it.
    state = campaigns.get_campaign(campaign_id)
    assert state["status"] == "paused"
    assert state["replan"]["status"] == "awaiting_agent"
    assert "no feasible" in state["replan"]["reason"].lower()
    assert any(event["type"] == "replan_requested" for event in state["events"])
    assert len(campaigns.list_campaigns()) == 1
    assert state["counters"]["runs_started"] == 0
    report = campaigns.campaign_report(campaign_id)
    assert report["budget"]["skipped_proposals"] == 2
    assert report["budget"]["used_runs"] == 0
    assert len(report["skipped"]) == 2
    assert report["audit"]["passed"] is True
