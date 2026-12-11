"""UI bridge: forwards ``core.events`` ui-topic events to SSE clients."""

import json
import asyncio
from fastapi import APIRouter, Request
from sse_starlette.sse import EventSourceResponse

from core import events

router = APIRouter()

active_clients = set()
main_loop = None


def _forward_to_clients(_topic, event):
    """Bus subscriber: hand one event to every connected SSE queue (thread-safe)."""
    loop = main_loop
    if not loop or not loop.is_running():
        return
    for client_queue in list(active_clients):
        try:
            loop.call_soon_threadsafe(client_queue.put_nowait, event)
        except Exception:
            pass


_subscription = events.subscribe(events.UI_TOPIC, _forward_to_clients)


@router.post("/broadcast")
async def broadcast_ui_event(data: dict):
    global main_loop
    main_loop = main_loop or asyncio.get_running_loop()
    events.publish(events.UI_TOPIC, data)
    return {"status": "ok"}


@router.get("/stream-bridge")
async def sse_bridge(request: Request):
    global main_loop
    main_loop = asyncio.get_running_loop()

    client_queue = asyncio.Queue()
    active_clients.add(client_queue)

    async def event_generator():
        try:
            while True:

                if await request.is_disconnected():
                    break

                message = await client_queue.get()
                yield {"data": json.dumps(message)}
        finally:

            if client_queue in active_clients:
                active_clients.remove(client_queue)

    return EventSourceResponse(event_generator())
