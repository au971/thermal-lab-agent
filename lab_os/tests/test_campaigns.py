import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401 - register ORM tables
from automation import campaigns
from api import routes_campaigns
from campaign_helpers import submit


@pytest.fixture
def campaign_db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'campaigns.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(campaigns, "SessionLocal", Session)
    yield Session
    engine.dispose()


def manifest(**overrides):
    base = {
        "objective": {"metric": "final_temp_c", "direction": "maximize"},
        "variables": [
            {"name": "target_c", "type": "float", "lower": 40, "upper": 80, "points": 3},
            {"name": "max_power_w", "type": "int", "lower": 4, "upper": 16, "points": 3},
        ],
        "budget": {"max_runs": 20},
        "template": {"kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1"},
    }
    base.update(overrides)
    return base


def test_manifest_is_normalized_and_invalid_designs_are_rejected(campaign_db):
    state = campaigns.create_campaign("Grid search", manifest())
    normalized = state["manifest"]
    assert normalized["objective"]["metric"] == "final_temp_c"
    assert "optimizer" not in normalized
    assert normalized["autonomy"] == {"approval": "campaign", "agent_wait_timeout_sec": 1800.0}
    assert normalized["budget"]["max_runs"] == 20
    assert normalized["variables"][1]["type"] == "int"

    with pytest.raises(ValueError, match="objective.metric"):
        campaigns.normalize_manifest({**manifest(), "objective": {}})
    with pytest.raises(ValueError, match="lower < upper"):
        campaigns.normalize_manifest(manifest(variables=[
            {"name": "target_c", "type": "float", "lower": 80, "upper": 40},
        ]))
    # The agent picks every candidate: no optimizer, no other autonomy mode.
    with pytest.raises(ValueError, match="optimizer is not supported"):
        campaigns.normalize_manifest(manifest(optimizer={"kind": "bayes"}))
    with pytest.raises(ValueError, match="next_candidate must be agent"):
        campaigns.normalize_manifest(manifest(autonomy={"next_candidate": "optimizer"}))
    with pytest.raises(ValueError, match="replan must be agent"):
        campaigns.normalize_manifest(manifest(autonomy={"replan": "draft"}))
    with pytest.raises(ValueError, match="max_runs"):
        campaigns.normalize_manifest(manifest(budget={"max_runs": 0}))


def test_state_machine_allows_only_the_declared_transitions(campaign_db):
    state = campaigns.create_campaign("Lifecycle", manifest())
    campaign_id = state["campaign_id"]

    with pytest.raises(campaigns.CampaignConflict, match="Cannot start"):
        campaigns.start_campaign(campaign_id)
    assert campaigns.update_campaign(campaign_id, name="Lifecycle v2")["name"] == "Lifecycle v2"

    assert campaigns.approve_campaign(campaign_id)["status"] == "approved"
    with pytest.raises(campaigns.CampaignConflict, match="Cannot edit"):
        campaigns.update_campaign(campaign_id, name="x")
    assert campaigns.start_campaign(campaign_id)["status"] == "running"
    assert campaigns.pause_campaign(campaign_id)["status"] == "paused"
    assert campaigns.resume_campaign(campaign_id)["status"] == "running"
    with pytest.raises(campaigns.CampaignConflict, match="Only draft or finished"):
        campaigns.delete_campaign(campaign_id)
    stopped = campaigns.stop_campaign(campaign_id)
    assert stopped["status"] == "stopped"
    assert stopped["finished_at"]
    assert campaigns.get_campaign(campaign_id)["status"] == "stopped"

    with pytest.raises(campaigns.CampaignConflict, match="Cannot resume"):
        campaigns.resume_campaign(campaign_id)


def test_campaign_elapsed_falls_back_to_lifecycle_timestamps(campaign_db):
    campaign_id = campaigns.create_campaign("Legacy elapsed", manifest())["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    campaigns.stop_campaign(campaign_id)
    state = campaigns.get_campaign(campaign_id)
    # A campaign whose elapsed_sec was never accumulated (a manual container).
    state.update({
        "elapsed_sec": 0.0,
        "running_since": None,
        "started_at": "2026-11-29T17:12:16.919+00:00",
        "finished_at": "2026-11-29T17:13:39.228+00:00",
    })
    assert campaigns.campaign_elapsed_sec(state) == pytest.approx(82.309, abs=0.01)
    state["finished_at"] = None
    state["status"] = "running"
    assert campaigns.campaign_elapsed_sec(state) > 0


def test_agent_candidate_submission_is_validated(campaign_db):
    campaign_id = campaigns.create_campaign(
        "Agent picks", manifest(budget={"max_runs": 2}),
    )["campaign_id"]
    result = campaigns.submit_candidate(
        campaign_id, {"target_c": 55, "max_power_w": 6}, note="manual pick",
    )
    candidate = result["candidate"]
    assert candidate["source"] == "agent"
    assert candidate["status"] == "proposed"

    with pytest.raises(ValueError, match="Unknown variable"):
        campaigns.submit_candidate(campaign_id, {"target_c": 55, "bogus": 1})
    with pytest.raises(ValueError, match="above"):
        campaigns.submit_candidate(campaign_id, {"target_c": 120, "max_power_w": 6})
    with pytest.raises(campaigns.CampaignConflict, match="in flight"):
        campaigns.submit_candidate(campaign_id, {"target_c": 55, "max_power_w": 6})
    campaigns.submit_candidate(campaign_id, {"target_c": 60, "max_power_w": 6})
    with pytest.raises(campaigns.CampaignConflict, match="allows 2 runs"):
        campaigns.submit_candidate(campaign_id, {"target_c": 65, "max_power_w": 6})


def test_observations_rank_candidates_and_build_a_report(campaign_db):
    campaign_id = campaigns.create_campaign("Observed", manifest())["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    candidates = submit(campaign_id, 3)["candidates"]

    result = campaigns.observe_candidate(
        campaign_id, candidates[0]["candidate_id"], {"final_temp_c": 61.2},
        run_id="20261127_120000",
    )
    assert result["candidate"]["status"] == "completed"
    assert result["campaign"]["best"]["value"] == 61.2

    campaigns.observe_candidate(
        campaign_id, candidates[1]["candidate_id"], {"final_temp_c": 78.5},
        run_id="20261127_121000",
    )
    campaigns.observe_candidate(
        campaign_id, candidates[2]["candidate_id"], {}, valid=False,
        failure_class="psu_loss", run_id="20261127_122000",
    )
    state = campaigns.get_campaign(campaign_id)
    assert state["best"]["candidate_id"] == candidates[1]["candidate_id"]
    assert state["counters"] == {"runs_started": 0, "runs_completed": 2, "runs_failed": 1}

    report = campaigns.campaign_report(campaign_id)
    assert report["objective"]["direction"] == "maximize"
    assert [row["value"] for row in report["ranked_candidates"]] == [78.5, 61.2]
    assert report["failures"][0]["failure_class"] == "psu_loss"
    assert report["budget"]["used_runs"] == 3
    assert report["budget"]["remaining_runs"] == 17

    with pytest.raises(ValueError, match="objective metric"):
        campaigns.observe_candidate(campaign_id, candidates[1]["candidate_id"], {"other": 1.0})
    with pytest.raises(campaigns.CampaignConflict, match="already has status"):
        campaigns.observe_candidate(campaign_id, candidates[1]["candidate_id"], {"final_temp_c": 1.0})


def test_unknown_campaign_and_candidate_are_reported(campaign_db):
    with pytest.raises(campaigns.CampaignNotFound):
        campaigns.get_campaign("campaign_20260101_000000")
    campaign_id = campaigns.create_campaign("Unknown candidate", manifest())["campaign_id"]
    with pytest.raises(campaigns.CampaignNotFound, match="Candidate"):
        campaigns.observe_candidate(campaign_id, "c0001", {"final_temp_c": 1.0})


def test_campaign_http_routes_map_outcomes_to_status_codes(campaign_db):
    app = FastAPI()
    app.include_router(routes_campaigns.router)
    client = TestClient(app)

    headers = {"X-Lab-Client": "web"}
    created = client.post("/api/campaigns", json={"name": "API", "manifest": manifest()},
                          headers=headers)
    assert created.status_code == 201
    campaign_id = created.json()["campaign_id"]
    assert client.get(f"/api/campaigns/{campaign_id}").status_code == 200
    assert client.get("/api/campaigns?status=flying").status_code == 422
    assert client.get("/api/campaigns/campaign_20260101_000000").status_code == 404
    assert client.post("/api/campaigns", json={"name": "bad", "manifest": {}}).status_code == 422

    assert client.post(f"/api/campaigns/{campaign_id}/start").status_code == 409
    approved = client.post(f"/api/campaigns/{campaign_id}/approve", headers=headers,
                           json={"note": "run 49/50 two rounds"})
    assert approved.status_code == 200
    assert approved.json()["approved_by"] == "web"
    assert approved.json()["approval_note"] == "run 49/50 two rounds"
    assert approved.json()["approved_at"]
    assert client.post(f"/api/campaigns/{campaign_id}/start", headers=headers).status_code == 200
    state = campaigns.get_campaign(campaign_id)
    assert state["events"][0]["detail"]["actor"] == "web"
    assert state["events"][-2]["detail"]["actor"] == "web"
    assert state["events"][-1]["detail"]["actor"] == "web"
    submitted = client.post(f"/api/campaigns/{campaign_id}/candidates", headers=headers,
                            json={"parameters": {"target_c": 55, "max_power_w": 6}})
    assert submitted.status_code == 201
    assert len(campaigns.get_campaign(campaign_id)["candidates"]) == 1
    assert client.post(f"/api/campaigns/{campaign_id}/suggest", json={"count": 1}).status_code in (404, 405)
    assert client.get(f"/api/campaigns/{campaign_id}/report").status_code == 200


def test_multi_objective_terms_are_scalarized(campaign_db):
    design = manifest(objective={"terms": [
        {"metric": "final_temp_c", "direction": "maximize", "weight": 1},
        {"metric": "max_temp_c", "direction": "minimize", "weight": 2},
    ]})
    state = campaigns.create_campaign("Multi", design)
    assert state["manifest"]["objective"]["metric"] == "scalarized"
    assert state["manifest"]["objective"]["direction"] == "maximize"
    campaign_id = state["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    candidates = submit(campaign_id, 2)["candidates"]

    campaigns.observe_candidate(campaign_id, candidates[0]["candidate_id"],
                                {"final_temp_c": 1.0, "max_temp_c": 0.1})
    campaigns.observe_candidate(campaign_id, candidates[1]["candidate_id"],
                                {"final_temp_c": 1.0, "max_temp_c": 0.5})
    best = campaigns.get_campaign(campaign_id)["best"]
    assert best["candidate_id"] == candidates[0]["candidate_id"]
    assert best["value"] == 0.8
    report = campaigns.campaign_report(campaign_id)
    assert [row["value"] for row in report["ranked_candidates"]] == [0.8, 0.0]
    assert report["objective"]["terms"][1]["direction"] == "minimize"


def test_metric_constraint_violation_invalidates_the_observation(campaign_db):
    design = manifest(constraints=[{"metric": "max_temp_c", "op": "<=", "value": 90}])
    campaign_id = campaigns.create_campaign("Constrained", design)["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    candidate = submit(campaign_id, 1)["candidates"][0]

    result = campaigns.observe_candidate(
        campaign_id, candidate["candidate_id"],
        {"final_temp_c": 75.0, "max_temp_c": 95.0},
    )
    observation = result["candidate"]["observation"]
    assert observation["valid"] is False
    assert observation["failure_class"] == "constraint_violation"
    assert observation["failure_detail"][0]["metric"] == "max_temp_c"
    assert campaigns.get_campaign(campaign_id)["best"] is None
    assert campaigns.campaign_report(campaign_id)["failures"][0]["failure_class"] == "constraint_violation"


def test_campaign_bundle_contains_state_and_report(campaign_db):
    import io
    import json
    import zipfile

    campaign_id = campaigns.create_campaign("Bundle", manifest())["campaign_id"]
    submit(campaign_id, 1)
    data = campaigns.campaign_bundle(campaign_id)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert {"campaign.json", "report.json", "README.txt"} <= set(archive.namelist())
        state = json.loads(archive.read("campaign.json"))
        report = json.loads(archive.read("report.json"))
    assert state["campaign_id"] == campaign_id
    assert report["campaign_id"] == campaign_id
    assert report["budget"]["used_runs"] == 0
    assert report["budget"]["proposed_runs"] == 1
    assert report["budget"]["generated_proposals"] == 1


def test_candidate_ids_are_contiguous_across_submissions(campaign_db):
    campaign_id = campaigns.create_campaign("IDs", manifest())["campaign_id"]
    first = submit(campaign_id, 3)["candidates"]
    assert [candidate["candidate_id"] for candidate in first] == ["c0001", "c0002", "c0003"]
    second = submit(campaign_id, 2)["candidates"]
    assert [candidate["candidate_id"] for candidate in second] == ["c0004", "c0005"]


def test_unknown_objective_or_constraint_metric_is_rejected(campaign_db):
    with pytest.raises(ValueError, match="Unknown objective metric"):
        campaigns.create_campaign("Bad", manifest(objective={"metric": "score"}))
    with pytest.raises(ValueError, match="Unknown constraint metric"):
        campaigns.create_campaign("Bad", manifest(
            constraints=[{"metric": "max_temp_reached_c", "op": "<=", "value": 60}]))


def test_target_objective_ranks_by_distance(campaign_db):
    design = manifest(objective={
        "metric": "final_temp_c", "direction": "minimize", "target_value": 50,
    })
    state = campaigns.create_campaign("Target", design)
    assert state["manifest"]["objective"]["direction"] == "minimize"
    campaign_id = state["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    candidates = submit(campaign_id, 2)["candidates"]

    campaigns.observe_candidate(campaign_id, candidates[0]["candidate_id"], {"final_temp_c": 40.0})
    campaigns.observe_candidate(campaign_id, candidates[1]["candidate_id"], {"final_temp_c": 48.0})

    best = campaigns.get_campaign(campaign_id)["best"]
    assert best["candidate_id"] == candidates[1]["candidate_id"]
    assert best["value"] == pytest.approx(2.0)
    assert best["metric_value"] == pytest.approx(48.0)
    assert best["target_value"] == 50


def test_agent_wait_time_is_excluded_from_the_elapsed_budget(campaign_db):
    campaign_id = campaigns.create_campaign(
        "Wait", manifest())["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    campaigns.record_agent_wait(campaign_id, time.time() - 120)

    state = campaigns.get_campaign(campaign_id)
    assert campaigns.campaign_elapsed_sec(state) < 5

    campaigns.submit_candidate(campaign_id, {"target_c": 50, "max_power_w": 6})
    state = campaigns.get_campaign(campaign_id)
    assert state["agent_wait_total_sec"] >= 120
    assert state["agent_wait_since"] is None


def test_agent_can_repeat_a_finished_candidate_but_not_an_in_flight_one(campaign_db):
    campaign_id = campaigns.create_campaign("Repeat", manifest())["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    params = {"target_c": 50, "max_power_w": 6}
    first = campaigns.submit_candidate(campaign_id, params)["candidate"]

    with pytest.raises(campaigns.CampaignConflict, match="in flight"):
        campaigns.submit_candidate(campaign_id, params)

    campaigns.observe_candidate(campaign_id, first["candidate_id"], {"final_temp_c": 50.0})
    repeated = campaigns.submit_candidate(campaign_id, params)["candidate"]
    assert repeated["candidate_id"] != first["candidate_id"]
    assert repeated["status"] == "proposed"
