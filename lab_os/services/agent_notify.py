"""Backend -> agent run-event notification through the durable event queue.

Nothing here calls the agent service. ``notify_run_event`` appends a
``run_event`` to ``services.agent_events``; the agent service consumes it by
long-polling. The return value keeps its old meaning: True when a live agent
session will receive the event, False when the browser fallback applies.
"""

from core import events as ui_events
from services import agent_events


def notify_run_event(session_id, payload):
    """Queue an event for the agent; False means the UI fallback is needed."""
    if not session_id:
        return False
    try:
        event = agent_events.publish("run_event", payload, session_id=session_id)
    except Exception as exc:  # noqa: BLE001 - fall back to the UI session
        print(f"[Run event] Could not queue agent event: {exc}")
        return False
    return bool(event["handled"])


def emit_run_event(session_id, payload, *, notify=True):
    """Queue the agent event (unless ``notify`` is False) and tell the browser.

    The browser event carries ``supervisor`` = whether the agent will handle it.
    Neither step ever raises into the caller.
    """
    handled = False
    if notify:
        try:
            handled = bool(notify_run_event(session_id, payload))
        except Exception as exc:  # noqa: BLE001 - the browser fallback still works
            print(f"[Run event] Agent notification failed: {exc}")
    try:
        ui_events.broadcast_event("run_event", {**payload, "supervisor": handled})
    except Exception:  # noqa: BLE001 - a UI event never blocks the caller
        pass
    return handled
