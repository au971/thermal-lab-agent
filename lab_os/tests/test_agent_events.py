"""Durable backend -> agent event queue (replaces the HTTP push to :3000)."""

import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api import routes_agent_events
from core import events as bus
from database import Base
from services import agent_events, agent_notify


@pytest.fixture
def queue(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(agent_events, "SessionLocal", sessionmaker(bind=engine))
    agent_events.reset_consumers()
    yield agent_events
    agent_events.reset_consumers()
    engine.dispose()


@pytest.fixture
def client(queue):
    app = FastAPI()
    app.include_router(routes_agent_events.router)
    return TestClient(app)


def test_without_a_consumer_session_events_stay_pending_for_later_delivery(queue):
    event = queue.publish("run_event", {"run_id": "r1"}, session_id="web-1")
    assert event["handled"] is False  # the browser fallback applies now
    assert event["status"] == "pending"  # and the agent still gets it when it is back
    assert [e["id"] for e in queue.list_events(status="pending")] == [event["id"]]
    assert event["payload"]["links"] == {"run_id": "r1", "campaign_id": None, "session_id": "web-1"}
    assert agent_notify.notify_run_event("web-1", {"run_id": "r1"}) is False


def test_handled_requires_a_fresh_heartbeat_listing_the_session(queue, monkeypatch):
    queue.heartbeat("agent-a", ["web-1"])
    assert queue.publish("run_event", {}, session_id="web-1")["handled"] is True
    assert queue.publish("run_event", {}, session_id="web-2")["handled"] is False
    assert agent_notify.notify_run_event(None, {}) is False

    clock = time.monotonic() + queue.HEARTBEAT_TTL_SEC + 1
    monkeypatch.setattr(agent_events.time, "monotonic", lambda: clock)
    assert queue.publish("run_event", {}, session_id="web-1")["handled"] is False
    assert [c["alive"] for c in queue.consumers()] == [False]


def test_notify_run_event_queues_a_pending_event_for_a_live_session(queue):
    queue.heartbeat("agent-a", ["web-1"])
    assert agent_notify.notify_run_event("web-1", {"run_id": "r9", "event": "finished"}) is True
    pending = queue.list_events(status="pending")
    assert [(e["kind"], e["session_id"], e["payload"]["run_id"]) for e in pending] == [
        ("run_event", "web-1", "r9")]


def test_emit_run_event_broadcasts_the_supervisor_flag(queue):
    seen = []
    token = bus.subscribe(bus.UI_TOPIC, lambda _t, p: seen.append(p))
    try:
        queue.heartbeat("agent-a", ["web-1"])
        assert agent_notify.emit_run_event("web-1", {"run_id": "a"}) is True
        assert agent_notify.emit_run_event("web-1", {"run_id": "b"}, notify=False) is False
    finally:
        bus.unsubscribe(token)
    assert seen == [
        {"action": "run_event", "payload": {"run_id": "a", "supervisor": True}},
        {"action": "run_event", "payload": {"run_id": "b", "supervisor": False}},
    ]
    assert [e["payload"]["run_id"] for e in queue.list_events()] == ["a"]


def test_long_poll_wakes_when_an_event_is_published(queue):
    queue.heartbeat("agent-a", ["web-1"])
    first = queue.publish("run_event", {"n": 1}, session_id="web-1")

    def later():
        time.sleep(0.3)
        queue.publish("run_event", {"n": 2}, session_id="web-1")

    threading.Thread(target=later).start()
    started = time.monotonic()
    found = queue.wait_for_events(after=first["id"], wait=10, status="pending")
    assert [e["payload"]["n"] for e in found] == [2]
    assert time.monotonic() - started < 5


def test_long_poll_returns_empty_after_the_wait(queue):
    started = time.monotonic()
    assert queue.wait_for_events(after=0, wait=0.3) == []
    assert 0.25 <= time.monotonic() - started < 3


def test_ack_moves_an_event_out_of_pending_once(queue):
    queue.heartbeat("agent-a", ["web-1"])
    event = queue.publish("run_event", {}, session_id="web-1")
    assert queue.ack(event["id"], "dropped", "session closed")["status"] == "dropped"
    with pytest.raises(agent_events.AgentEventConflict):
        queue.ack(event["id"])
    assert queue.list_events(status="pending") == []


def test_request_returns_the_consumer_response(queue):
    queue.heartbeat("agent-a", [])
    published = []
    token = bus.subscribe(agent_events.TOPIC, lambda _t, e: published.append(e))

    def consumer():
        deadline = time.monotonic() + 5
        while not published and time.monotonic() < deadline:
            time.sleep(0.01)
        queue.respond(published[0]["id"], {"extend_hold_sec": 120, "reason": "longer"})

    try:
        threading.Thread(target=consumer).start()
        answer = queue.request("attempt_review", {"run_id": "r1"}, timeout=5)
    finally:
        bus.unsubscribe(token)
    assert answer == {"extend_hold_sec": 120, "reason": "longer"}
    assert queue.get_event(published[0]["id"])["status"] == "responded"


def test_request_without_a_consumer_answers_none_immediately(queue):
    started = time.monotonic()
    assert queue.request("attempt_review", {}, timeout=30) is None
    assert time.monotonic() - started < 1
    [event] = queue.list_events(kind="attempt_review")
    assert event["status"] == "expired"  # nobody will answer it later either
    assert "No agent consumer" in event["note"]


def test_request_timeout_expires_and_rejects_a_late_answer(queue):
    queue.heartbeat("agent-a", [])
    assert queue.request("attempt_review", {}, timeout=0.2) is None
    event = queue.list_events(kind="attempt_review")[0]
    assert event["status"] == "expired"
    with pytest.raises(agent_events.AgentEventConflict):
        queue.respond(event["id"], {"extend_hold_sec": 0})


def test_restart_expires_requests_nobody_waits_for(queue):
    queue._insert("attempt_review", {}, None, handled=True, expects_response=True)
    queue._insert("run_event", {}, "web-1", handled=True, expects_response=False)
    assert queue.expire_orphaned_requests() == 1
    statuses = {e["kind"]: e["status"] for e in queue.list_events()}
    assert statuses == {"attempt_review": "expired", "run_event": "pending"}


def test_http_api_heartbeat_poll_ack_and_respond(client, queue):
    assert client.post("/api/agent-events/heartbeat",
                       json={"consumer": "agent-a", "sessions": ["web-1"]}).json()["ok"] is True
    agent_notify.notify_run_event("web-1", {"run_id": "r1"})
    polled = client.get("/api/agent-events",
                        params={"after": 0, "wait": 2, "status": "pending"}).json()
    assert polled["cursor"] == polled["events"][0]["id"]
    event_id = polled["events"][0]["id"]
    assert client.post(f"/api/agent-events/{event_id}/ack", json={}).json()["status"] == "acked"
    assert client.post(f"/api/agent-events/{event_id}/ack", json={}).status_code == 409
    assert client.post(f"/api/agent-events/{event_id}/respond",
                       json={"response": {"x": 1}}).status_code == 409
    assert client.get("/api/agent-events/999999").status_code == 404
    assert client.get("/api/agent-events", params={"status": "bogus"}).status_code == 400
    assert queue.consumers()[0]["sessions"] == ["web-1"]


def test_attempt_review_goes_through_the_queue(queue):
    from automation.runs import executor

    review = {"attempts": [{"outcome": {"holds": []}}], "reason": "short"}
    plan = {"session_id": "web-1", "spec": {}}
    with pytest.raises(ValueError, match="No agent reviewer"):
        executor._review_attempt(plan, review, time.time() + 600, run_id="run-1")

    queue.heartbeat("agent-a", ["web-1"])
    published = []
    token = bus.subscribe(agent_events.TOPIC, lambda _t, e: published.append(e))

    def consumer(answer):
        deadline = time.monotonic() + 5
        while not published and time.monotonic() < deadline:
            time.sleep(0.01)
        queue.respond(published.pop()["id"], answer)

    try:
        threading.Thread(target=consumer, args=({"extend_hold_sec": 60, "reason": "r"},)).start()
        answer = executor._review_attempt(plan, review, time.time() + 600, run_id="run-1")
        assert answer == {"extend_hold_sec": 60, "reason": "r"}
        event = queue.list_events(kind="attempt_review")[-1]
        assert event["payload"]["run_id"] == "run-1"
        assert event["payload"]["evidence"]["attempt_count"] == 1

        threading.Thread(target=consumer, args=({"error": "model unavailable"},)).start()
        with pytest.raises(ValueError, match="model unavailable"):
            executor._review_attempt(plan, review, time.time() + 600, run_id="run-1")
    finally:
        bus.unsubscribe(token)


def test_backend_code_no_longer_calls_the_agent_port():
    """The backend reaches the agent only through the event queue."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    offenders = []
    for package in ("automation", "core", "services", "api", "devices", "instruments"):
        for path in (root / package).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if ":3000" in text or "LAB_OS_AGENT_PORT" in text or "/api/agent/" in text:
                offenders.append(str(path.relative_to(root)))
    assert offenders == []
