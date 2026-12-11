"""Agent activity timeline and operator takeover."""

import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
from api import routes_activity, routes_campaigns, routes_experiment_runs, routes_protocols
from automation import campaigns, operator_control
from automation.runs import events as run_events
from models import ExperimentRunDB
from services import agent_events, lab_notes


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setattr(campaigns, "SessionLocal", database.SessionLocal)
    agent_events.reset_consumers()
    yield
    agent_events.reset_consumers()


@pytest.fixture
def client(lab):
    app = FastAPI()
    for module in (routes_activity, routes_campaigns, routes_experiment_runs, routes_protocols):
        app.include_router(module.router)
    return TestClient(app)


def tick():
    time.sleep(0.003)  # distinct millisecond timestamps keep the order exact


def manifest():
    return {
        "objective": {"metric": "final_temp_c", "direction": "maximize"},
        "variables": [{"name": "target_c", "type": "float", "lower": 40, "upper": 80}],
        "budget": {"max_runs": 2},
        "template": {"kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1"},
    }


def add_run(run_id, at=None, **state):
    with database.SessionLocal() as db:
        row = ExperimentRunDB(run_id=run_id, status="running", created_at="2026-12-09T00:00:00+00:00",
                              state={"run_id": run_id, **state})
        db.add(row)
        db.flush()
        run_events.record(row, "started", {"source": "campaign"}, db=db, at=at)
        db.commit()


def finish_run(run_id, status="succeeded", reason="Protocol completed."):
    with database.SessionLocal() as db:
        row = db.get(ExperimentRunDB, run_id)
        row.status = status
        row.state = {**row.state, "status": status}
        run_events.record(row, "finished", {"status": status, "reason": reason}, db=db)
        db.commit()


def wake(campaign_id, run_id=None):
    event = agent_events.publish("run_event", {
        "event": "campaign_decision", "campaign_id": campaign_id, "run_id": run_id,
        "reason": "candidate_finished" if run_id else "waiting_for_first_candidate"})
    agent_events.ack(event["id"], note="Turn ran.")
    return event


def run_one_candidate(campaign_id, run_id, target, note):
    wake(campaign_id)
    tick()
    candidate = campaigns.submit_candidate(campaign_id, {"target_c": target}, note=note)["candidate"]
    tick()
    add_run(run_id, campaign_id=campaign_id, plan={"name": f"Candidate {target} °C", "campaign_id": campaign_id})
    campaigns.mark_candidate_running(campaign_id, candidate["candidate_id"], run_id)
    tick()
    lab_notes.record_protocol_run(run_id, {
        "hypothesis": f"{target} °C is reachable", "observed": target - 0.4,
        "decision": {"action": "accept", "reason": "held within 1 °C", "confidence": 0.8}},
        status="succeeded", name=f"Candidate {target} °C", campaign_id=campaign_id)
    tick()
    finish_run(run_id)
    tick()
    campaigns.observe_candidate(campaign_id, candidate["candidate_id"],
                                {"final_temp_c": target - 0.4}, run_id=run_id)
    tick()


def test_the_timeline_shows_a_whole_campaign(client):
    campaign_id = campaigns.create_campaign("Hottest safe plate", manifest(),
                                            session_id="web-1")["campaign_id"]
    tick()
    campaigns.approve_campaign(campaign_id)
    tick()
    campaigns.start_campaign(campaign_id)
    tick()
    run_one_candidate(campaign_id, "protocol_20261209_100000", 60, "middle of the range first")
    client.post(f"/api/campaigns/{campaign_id}/takeover", headers={"X-Lab-Client": "web"})
    tick()
    client.post(f"/api/campaigns/{campaign_id}/handback", headers={"X-Lab-Client": "web"})
    tick()
    run_one_candidate(campaign_id, "protocol_20261209_101000", 75, "60 °C held; push higher")
    wake(campaign_id, "protocol_20261209_101000")
    tick()
    campaigns.complete_campaign(campaign_id, reason="budget used")
    tick()
    # Unrelated activity stays out of the campaign's timeline.
    lab_notes.add(conclusion="unrelated note")
    add_run("protocol_20261209_120000", plan={"name": "Other"})

    body = client.get("/api/activity", params={"campaign_id": campaign_id}).json()
    titles = [item["title"] for item in body["items"]]
    candidate = ["Agent woken: next candidate", "Candidate submitted", "Started", "Candidate started",
                 "Note: Candidate {} °C", "Finished", "Candidate observed"]
    expected = (["Created", "Approved", "Started"]
                + [t.format(60) for t in candidate]
                + ["Paused", "Operator took over", "Handed back to the agent", "Resumed"]
                + [t.format(75) for t in candidate]
                + ["Agent woken: next candidate", "Completed"])
    assert [t for t in titles if t != "Run attached"] == expected, titles
    assert body["scope"]["name"] == "Hottest safe plate"
    assert body["scope"]["status"] == "completed"
    assert body["scope"]["runs"] == ["protocol_20261209_100000", "protocol_20261209_101000"]

    submitted = [item for item in body["items"] if item["kind"] == "candidate_submitted"]
    assert "middle of the range first" in submitted[0]["summary"]  # why
    note = next(item for item in body["items"] if item["source"] == "note")
    assert note["summary"] == "accept: held within 1 °C"  # what it concluded
    woken = next(item for item in body["items"] if item["source"] == "agent_event")
    assert woken["summary"].endswith("agent handled it: Turn ran.")  # what came of it
    assert woken["session_id"] == "web-1"
    finished = next(item for item in body["items"] if item["kind"] == "finished")
    assert finished["run_name"] == "Candidate 60 °C"

    assert len(client.get("/api/activity", params={"campaign_id": campaign_id, "limit": 3}).json()["items"]) == 3
    assert client.get("/api/activity", params={"campaign_id": "nope"}).status_code == 404
    assert client.get("/api/activity", params={"campaign_id": "a", "run_id": "b"}).status_code == 422


def test_a_run_timeline_includes_its_child_runs(client):
    add_run("protocol_20261209_090000", plan={"name": "Parent"})
    add_run("loop_20261209_090001", parent_run_id="protocol_20261209_090000")
    add_run("protocol_20261209_090002", plan={"name": "Sibling"})
    lab_notes.add(observed="child drifted", run_id="loop_20261209_090001")
    body = client.get("/api/activity", params={"run_id": "protocol_20261209_090000"}).json()
    assert {item["run_id"] for item in body["items"]} == {
        "protocol_20261209_090000", "loop_20261209_090001"}
    assert any(item["summary"] == "child drifted" for item in body["items"])
    assert client.get("/api/activity", params={"run_id": "protocol_20261209_999999"}).status_code == 404
    everything = client.get("/api/activity").json()
    assert everything["scope"]["runs"] is None and everything["total"] >= 4


def test_takeover_keeps_the_agent_out_until_handed_back(client):
    campaign_id = campaigns.create_campaign("Takeover", manifest(), session_id="web-1")["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    agent_events.heartbeat("agent-a", ["web-1"])

    taken = client.post(f"/api/campaigns/{campaign_id}/takeover", headers={"X-Lab-Client": "web"}).json()
    assert taken["paused"] is True and taken["operator_control"]["by"] == "web"
    assert campaigns.get_campaign(campaign_id)["status"] == "paused"

    agent = {"X-Lab-Client": "agent"}
    refused = client.post(f"/api/campaigns/{campaign_id}/resume", headers=agent)
    assert refused.status_code == 409 and "taken over" in refused.json()["detail"]
    assert client.post(f"/api/campaigns/{campaign_id}/candidates", headers=agent,
                       json={"parameters": {"target_c": 50}}).status_code == 409
    assert client.post(f"/api/campaigns/{campaign_id}/candidates", headers={"X-Lab-Client": "mcp"},
                       json={"parameters": {"target_c": 50}}).status_code == 409

    # A wake-up for the campaign reaches the operator inbox, not the agent.
    event = agent_events.publish("run_event", {"event": "campaign_decision", "campaign_id": campaign_id})
    assert (event["status"], event["handled"]) == ("inbox", False)
    assert "taken over" in event["note"]

    # The operator can still act; handing back resumes and lets the agent in again.
    assert client.post(f"/api/campaigns/{campaign_id}/candidates", headers={"X-Lab-Client": "web"},
                       json={"parameters": {"target_c": 50}}).status_code == 201
    back = client.post(f"/api/campaigns/{campaign_id}/handback", headers={"X-Lab-Client": "web"}).json()
    assert back["resumed"] is True
    assert campaigns.get_campaign(campaign_id)["status"] == "running"
    assert agent_events.publish("run_event", {"event": "campaign_decision",
                                              "campaign_id": campaign_id})["status"] == "pending"


def test_run_takeover_blocks_agent_commands_but_not_stop(client, monkeypatch):
    from automation import protocol_runs

    add_run("protocol_20261209_110000", plan={"name": "Hold"})
    calls = []
    monkeypatch.setattr(protocol_runs, "request_pause", lambda run_id: calls.append(("pause", run_id)) or True)
    monkeypatch.setattr(protocol_runs, "request_resume", lambda run_id: calls.append(("resume", run_id)) or True)
    monkeypatch.setattr(protocol_runs, "request_stop", lambda run_id: calls.append(("stop", run_id)) or True)
    from automation import controller
    monkeypatch.setattr(controller, "stop_control", lambda: None)

    run_id = "protocol_20261209_110000"
    assert client.post(f"/api/experiment-runs/{run_id}/takeover").json()["paused"] is True
    assert operator_control.status("run", run_id)["by"] == "operator"
    agent = {"X-Lab-Client": "agent"}
    for action in ("resume", "continue", "skip", "modify"):
        response = client.post(f"/api/protocols/{run_id}/command", headers=agent, json={"action": action})
        assert response.status_code == 409, action
    assert client.post(f"/api/protocols/{run_id}/command", headers=agent,
                       json={"action": "stop"}).status_code == 200
    assert client.post(f"/api/experiment-runs/{run_id}/handback").json()["resumed"] is True
    assert operator_control.status("run", run_id) is None
    assert calls == [("pause", run_id), ("stop", run_id), ("resume", run_id)]
    kinds = [item["kind"] for item in client.get("/api/activity", params={"run_id": run_id}).json()["items"]]
    assert kinds == ["started", "operator_takeover", "operator_handback"]
    assert client.post("/api/experiment-runs/protocol_20261209_999999/takeover").status_code == 404


def _protocol_with_loop(run_id, child_id, task_id=None, title=None, observed=None):
    plan = {"name": f"Run {run_id[-2:]}", "task_id": task_id, "task_title": title, "session_id": "web-1"}
    # The run took ten minutes: its start lies before the measured milestones.
    started = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    add_run(run_id, at=started, plan=plan, kind="protocol", session_id="web-1",
            science={"observed": observed} if observed else {})
    add_run(child_id, at=started, parent_run_id=run_id, kind="autonomous_loop")
    with database.SessionLocal() as db:
        # The child's start carries what it is; same moment as the parent's.
        row = db.get(ExperimentRunDB, child_id)
        run_events.record(row, "science", {"fields": ["observed"]}, db=db)
        db.commit()
    lab_notes.record_protocol_run(run_id, {"observed": observed or {"x": 1}}, status="succeeded")
    finish_run(child_id, reason="Autonomous loop completed.")
    finish_run(run_id)
    event = agent_events.publish("run_event", {"event": "finished", "run_id": run_id,
                                               "reason": "Protocol completed."}, session_id="web-1")
    agent_events.ack(event["id"], note="Replied: Reached 50 °C after 3m 12s; hold stayed within 1 °C.")


def test_compact_view_folds_child_runs_and_noise_and_leaves_the_reply_to_the_chat(client):
    _protocol_with_loop("protocol_20261210_010000_001", "loop_20261210_010000", observed={
        "target_c": 50, "reached_at_sec": 192, "peak_temp_c": 51.2, "peak_at_sec": 210,
        "overshoot_c": 1.2, "final_temp_c": 49.8, "hold_min_temp_c": 49.1,
        "hold_max_temp_c": 51.2, "peak_power_w": 5.9})
    params = {"run_id": "protocol_20261210_010000_001"}

    raw = client.get("/api/activity", params=params).json()["items"]
    assert len([i for i in raw if i["kind"] == "started"]) == 2  # raw keeps everything

    items = client.get("/api/activity", params={**params, "view": "compact"}).json()["items"]
    titles = [item["title"] for item in items]
    # The agent's report on a finished run is in the chat, not repeated here.
    assert titles == ["Started", "Reached 50 °C", "Peak 51.2 °C", "Finished"], titles
    by_title = {item["title"]: item for item in items}
    assert by_title["Started"]["merged"][0]["run_id"] == "loop_20261210_010000"
    assert by_title["Started"]["summary"] == "heat/cool loop"
    assert by_title["Reached 50 °C"]["summary"] == "after 3m 12s"
    assert by_title["Reached 50 °C"]["source"] == "measurement"
    assert by_title["Peak 51.2 °C"]["summary"] == "1.2 °C over the target"
    # A generic reason is dropped; the measured facts take its place.
    assert by_title["Finished"]["summary"] == "final 49.8 °C · hold 49.1–51.2 °C · peak power 5.9 W"
    assert any(i["source"] == "agent_event" for i in raw)  # still stored, raw view
    assert client.get("/api/activity", params={**params, "view": "nope"}).status_code == 422


def test_a_request_timeline_covers_every_run_it_started(client):
    _protocol_with_loop("protocol_20261210_020000_001", "loop_20261210_020000",
                        task_id="req-t1", title="Find the minimum power for 50 °C")
    tick()
    _protocol_with_loop("protocol_20261210_020500_001", "loop_20261210_020500",
                        task_id="req-t1", title="Find the minimum power for 50 °C")
    _protocol_with_loop("protocol_20261210_030000_001", "loop_20261210_030000", task_id="req-other")

    body = client.get("/api/activity", params={"task_id": "req-t1", "view": "compact"}).json()
    assert body["scope"]["name"] == "Find the minimum power for 50 °C"
    assert body["scope"]["session_id"] == "web-1"
    assert body["scope"]["status"] == "succeeded"
    assert set(body["scope"]["runs"]) == {
        "protocol_20261210_020000_001", "loop_20261210_020000",
        "protocol_20261210_020500_001", "loop_20261210_020500"}
    assert [item["title"] for item in body["items"]].count("Started") == 2
    assert {item["run_name"] for item in body["items"] if item["title"] == "Started"} == {"Run 01"}
    assert client.get("/api/activity", params={"task_id": "req-none"}).status_code == 404
    assert client.get("/api/activity", params={"task_id": "a", "run_id": "b"}).status_code == 422


def test_loop_rounds_become_milestones_and_facts(client):
    rounds = [
        {"round": 1, "started_at": "2026-12-10T00:44:43.000+00:00", "start_temp_c": 33.6,
         "peak_temp_c": 51.4, "peak_at_sec": 40, "end_temp_c": 34.9, "heat_sec": 40,
         "mean_heat_power_w": 7.28, "heat_target_c": 50, "heat_target_reached_at_sec": 30},
        {"round": 2, "started_at": "2026-12-10T00:48:54.000+00:00", "start_temp_c": 34.8,
         "peak_temp_c": 36.8, "peak_at_sec": 180, "end_temp_c": 35.1, "heat_sec": 180,
         "mean_heat_power_w": 0.9, "heat_target_c": 50},
    ]
    _protocol_with_loop("protocol_20261210_004439_049", "loop_20261210_004439",
                        observed={"rounds_done": 2, "total_rounds": 2, "final_temp_c": 35.1, "rounds": rounds})
    items = client.get("/api/activity", params={"run_id": "protocol_20261210_004439_049",
                                                "view": "compact"}).json()["items"]
    by_kind = [item for item in items if item["kind"] == "round_peak"]
    assert [item["title"] for item in by_kind] == ["Round 1: peak 51.4 °C", "Round 2: peak 36.8 °C"]
    assert by_kind[0]["at"].startswith("2026-12-10T00:45:23")
    assert by_kind[0]["summary"] == "from 33.6 °C · heated 40s at 7.3 W · 50 °C reached at 30s · ended 34.9 °C"
    assert "50 °C not reached" in by_kind[1]["summary"]
    finished = next(item for item in items if item["title"] == "Finished")
    assert "2/2 rounds" in finished["summary"] and "peaks 51.4/36.8 °C" in finished["summary"]
