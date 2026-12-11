"""In-process event bus.

Publishers (hardware drivers, automation, services) never know who listens.
Subscribers (the SSE UI bridge, the agent-event queue, tests) register a
callback for one topic or for every topic (``"*"``).

Callbacks run synchronously in the publisher's thread, so they must be quick
and must not block; a failing subscriber is logged and never affects the
publisher or the other subscribers.
"""

from __future__ import annotations

import itertools
import logging
import threading
from typing import Any, Callable

WILDCARD = "*"
UI_TOPIC = "ui"

Callback = Callable[[str, Any], None]

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_ids = itertools.count(1)
_subscribers: dict[int, tuple[str, Callback]] = {}


def subscribe(topic: str, callback: Callback) -> int:
    """Register ``callback(topic, payload)``; returns a token for unsubscribe."""
    if not topic:
        raise ValueError("topic is required")
    if not callable(callback):
        raise TypeError("callback must be callable")
    with _lock:
        token = next(_ids)
        _subscribers[token] = (topic, callback)
    return token


def unsubscribe(token: int) -> bool:
    with _lock:
        return _subscribers.pop(token, None) is not None


def publish(topic: str, payload: Any = None) -> int:
    """Deliver ``payload`` to the topic's and wildcard subscribers.

    Returns the number of subscribers that received it without raising.
    """
    with _lock:
        targets = [cb for (t, cb) in _subscribers.values() if t == topic or t == WILDCARD]
    delivered = 0
    for callback in targets:
        try:
            callback(topic, payload)
            delivered += 1
        except Exception as exc:  # noqa: BLE001 - one bad subscriber never breaks the bus
            _log.warning("[events] subscriber failed on %s: %s", topic, exc)
    return delivered


def broadcast_event(action: str, payload: dict | None = None) -> int:
    """Publish a frontend UI event (``{action, payload}``) on the ui topic."""
    return publish(UI_TOPIC, {"action": action, "payload": payload or {}})


def subscriber_count(topic: str | None = None) -> int:
    with _lock:
        if topic is None:
            return len(_subscribers)
        return sum(1 for (t, _) in _subscribers.values() if t == topic)
