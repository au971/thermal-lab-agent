"""core.events bus and its SSE forwarding."""

import asyncio
import threading

from core import events


def test_publish_reaches_topic_and_wildcard_subscribers_only():
    seen = []
    a = events.subscribe("alpha", lambda t, p: seen.append(("alpha-sub", t, p)))
    w = events.subscribe("*", lambda t, p: seen.append(("wild", t, p)))
    b = events.subscribe("beta", lambda t, p: seen.append(("beta-sub", t, p)))
    try:
        assert events.publish("alpha", {"x": 1}) == 2
    finally:
        for token in (a, w, b):
            events.unsubscribe(token)
    assert ("alpha-sub", "alpha", {"x": 1}) in seen
    assert ("wild", "alpha", {"x": 1}) in seen
    assert not any(entry[0] == "beta-sub" for entry in seen)


def test_unsubscribe_stops_delivery_and_reports_unknown_tokens():
    seen = []
    token = events.subscribe("gamma", lambda t, p: seen.append(p))
    assert events.unsubscribe(token) is True
    assert events.unsubscribe(token) is False
    events.publish("gamma", 1)
    assert seen == []


def test_a_failing_subscriber_does_not_break_the_others():
    seen = []

    def boom(_t, _p):
        raise RuntimeError("bad subscriber")

    tokens = [events.subscribe("delta", boom),
              events.subscribe("delta", lambda t, p: seen.append(p))]
    try:
        assert events.publish("delta", "ok") == 1
    finally:
        for token in tokens:
            events.unsubscribe(token)
    assert seen == ["ok"]


def test_concurrent_publish_and_subscribe_is_thread_safe():
    counter = {"n": 0}
    lock = threading.Lock()

    def count(_t, _p):
        with lock:
            counter["n"] += 1

    token = events.subscribe("eps", count)
    churn_tokens = []

    def publisher():
        for _ in range(200):
            events.publish("eps", None)

    def churner():
        for _ in range(200):
            churn_tokens.append(events.subscribe("other", lambda t, p: None))
            events.unsubscribe(churn_tokens.pop())

    threads = [threading.Thread(target=publisher) for _ in range(4)] + [threading.Thread(target=churner)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    events.unsubscribe(token)
    assert counter["n"] == 800


def test_broadcast_event_wraps_action_and_payload_on_the_ui_topic():
    seen = []
    token = events.subscribe(events.UI_TOPIC, lambda t, p: seen.append(p))
    try:
        events.broadcast_event("state_changed", {"domain": "power"})
        events.broadcast_event("show_system_toast")
    finally:
        events.unsubscribe(token)
    assert seen == [
        {"action": "state_changed", "payload": {"domain": "power"}},
        {"action": "show_system_toast", "payload": {}},
    ]


def test_ui_events_are_forwarded_to_sse_client_queues_from_any_thread(monkeypatch):
    from api import routes_ui

    async def scenario():
        queue = asyncio.Queue()
        monkeypatch.setattr(routes_ui, "main_loop", asyncio.get_running_loop())
        monkeypatch.setattr(routes_ui, "active_clients", {queue})
        worker = threading.Thread(
            target=events.broadcast_event, args=("state_changed", {"domain": "laser"}))
        worker.start()
        worker.join()
        return await asyncio.wait_for(queue.get(), timeout=2)

    message = asyncio.run(scenario())
    assert message == {"action": "state_changed", "payload": {"domain": "laser"}}


def test_hardware_and_automation_layers_publish_through_the_bus():
    """No core/automation/services module keeps a private broadcast function."""
    from automation.control import runtime
    from services import agent_notify, loop_io

    assert agent_notify.ui_events is events
    for module in (runtime, loop_io):
        assert module.broadcast_event is events.broadcast_event
