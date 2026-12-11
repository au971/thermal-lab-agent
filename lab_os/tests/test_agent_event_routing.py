"""Agent events as a wake-up mechanism: routing, inbox, expiry, device watch."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api import routes_agent_events
from core import events as bus
from database import Base
from models import AgentEventDB, CampaignDB, ExperimentRunDB
from services import agent_events, device_watch


@pytest.fixture
def queue(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(agent_events, "SessionLocal", sessionmaker(bind=engine))
    agent_events.reset_consumers()
    device_watch.reset()
    yield agent_events
    agent_events.reset_consumers()
    device_watch.reset()
    engine.dispose()


@pytest.fixture
def client(queue):
    app = FastAPI()
    app.include_router(routes_agent_events.router)
    return TestClient(app)


def _run(queue, run_id, **state):
    with queue.SessionLocal() as db:
        db.add(ExperimentRunDB(run_id=run_id, status="running", created_at="2026-12-09T00:00:00",
                               state={"run_id": run_id, **state}))
        db.commit()


def _campaign(queue, campaign_id, session_id):
    with queue.SessionLocal() as db:
        db.add(CampaignDB(campaign_id=campaign_id, status="running",
                          created_at="2026-12-09T00:00:00",
                          state={"campaign_id": campaign_id, "session_id": session_id}))
        db.commit()


def test_an_event_without_a_session_is_routed_through_its_run(queue):
    _run(queue, "r1", plan={"session_id": "web-7"})
    event = queue.publish("lease_expired", {"owner": "run:r1", "resource": "dc:mp711057:CH1"})
    assert (event["status"], event["session_id"]) == ("pending", "web-7")
    assert event["payload"]["links"] == {"run_id": "r1", "campaign_id": None, "session_id": "web-7"}


def test_campaign_and_parent_runs_supply_the_session(queue):
    _campaign(queue, "c1", "web-camp")
    _run(queue, "child", campaign_id="c1")
    _run(queue, "parent", plan={"session_id": "web-parent"})
    _run(queue, "grandchild", parent_run_id="parent")
    assert queue.publish("device_offline", {"owner": "run:child"})["session_id"] == "web-camp"
    assert queue.publish("safety_trip", {"owners": ["loop:x", "run:grandchild"]})[
        "session_id"] == "web-parent"
    by_campaign = queue.publish("run_event", {"campaign_id": "c1", "event": "campaign_decision"})
    assert by_campaign["session_id"] == "web-camp"


def test_an_unroutable_event_goes_to_the_inbox_and_tells_the_ui(queue):
    seen = []
    token = bus.subscribe(bus.UI_TOPIC, lambda _t, payload: seen.append(payload))
    try:
        event = queue.publish("safety_trip", {"cam_id": "cam2", "temp_c": 101.0})
    finally:
        bus.unsubscribe(token)
    assert (event["status"], event["session_id"], event["handled"]) == ("inbox", None, False)
    assert queue.list_events(status="pending") == []
    assert {"action": "state_changed", "payload": {"domain": "agent_inbox"}} in seen


def test_the_operator_routes_or_dismisses_inbox_events(client, queue):
    first = queue.publish("device_offline", {"device_id": "mp711057"})
    second = queue.publish("device_offline", {"device_id": "spd3303c"})
    inbox = client.get("/api/agent-events", params={"status": "inbox"}).json()["events"]
    assert [e["id"] for e in inbox] == [first["id"], second["id"]]

    queue.heartbeat("agent-a", ["web-1"])
    routed = client.post(f"/api/agent-events/{first['id']}/route", json={"session_id": "web-1"}).json()
    assert (routed["status"], routed["session_id"], routed["handled"]) == ("pending", "web-1", True)
    assert routed["payload"]["links"]["session_id"] == "web-1"
    assert client.post(f"/api/agent-events/{first['id']}/route",
                       json={"session_id": "web-2"}).status_code == 409

    dismissed = client.post(f"/api/agent-events/{second['id']}/dismiss", json={}).json()
    assert (dismissed["status"], dismissed["note"]) == ("dropped", "Dismissed by the operator.")
    assert client.get("/api/agent-events", params={"status": "inbox"}).json()["events"] == []
    assert client.post("/api/agent-events/999/route", json={"session_id": "x"}).status_code == 404


def test_stale_pending_events_are_closed_instead_of_waking_the_agent(queue):
    fresh = queue.publish("run_event", {"run_id": "new"}, session_id="web-1")
    old = queue.publish("run_event", {"run_id": "old"}, session_id="web-1")
    with queue.SessionLocal() as db:
        row = db.get(AgentEventDB, old["id"])
        row.created_at = (datetime.now().astimezone() - timedelta(hours=7)).isoformat()
        db.commit()
    delivered = queue.wait_for_events(after=0, status="pending")
    assert [e["id"] for e in delivered] == [fresh["id"]]
    closed = queue.get_event(old["id"])
    assert closed["status"] == "expired" and "stale" in closed["note"]


def test_device_watch_publishes_offline_and_online_transitions(queue, monkeypatch):
    _run(queue, "r5", plan={"session_id": "web-5"})
    monkeypatch.setattr(device_watch, "_holder", lambda device_id: (
        {"owner": "run:r5", "resource": f"dc:{device_id}:CH1"} if device_id == "mp711057" else None))
    assert device_watch.check_once({"mp711057": True, "laser:808": True}) == []
    assert device_watch.check_once({"mp711057": True, "laser:808": True}) == []

    offline = device_watch.check_once({"mp711057": False, "laser:808": False})
    assert [(e["kind"], e["status"], e["session_id"]) for e in offline] == [
        ("device_offline", "pending", "web-5"), ("device_offline", "inbox", None)]
    assert offline[0]["payload"]["device_id"] == "mp711057"
    assert offline[0]["payload"]["evidence"] == {"previous": True, "current": False}

    online = device_watch.check_once({"mp711057": True, "laser:808": False})
    assert [(e["kind"], e["payload"]["device_id"]) for e in online] == [("device_online", "mp711057")]


def test_device_watch_reads_connection_flags_without_instrument_io(monkeypatch):
    class Power:
        @staticmethod
        def get_devices():
            return [{"id": "mp711057", "connected": True}, {"id": "spd3303c", "connected": False}]

    class Laser:
        kind, device_id = "laser", "laser:808"

        @staticmethod
        def health():
            return {"connected": True}

    class Camera:
        kind, device_id = "camera", "cam1"

        @staticmethod
        def health():
            raise AssertionError("cameras are not watched")

    class Registry:
        @staticmethod
        def all():
            return [Laser(), Camera()]

    import core.power_supply as power_supply
    import devices.service as device_service
    monkeypatch.setattr(power_supply, "power_ctrl", Power())
    monkeypatch.setattr(device_service, "get_registry", lambda: Registry())
    assert device_watch.connection_states() == {
        "mp711057": True, "spd3303c": False, "laser:808": True}
