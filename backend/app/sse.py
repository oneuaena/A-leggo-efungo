"""In-memory fan-out. The durable copy always lives in DomainEvent first."""

from __future__ import annotations

import asyncio
from collections import defaultdict

_subscribers: dict[str, list[asyncio.Queue]] = defaultdict(list)
_closed_cases: set[str] = set()
_chat_stream_cancellations: dict[str, set[asyncio.Event]] = defaultdict(set)


def _case_deleted_event(case_id: str) -> dict:
    return {
        "id": None,
        "event_type": "case_deleted",
        "case_id": case_id,
        "payload": {"terminal": True},
        "created_at": "",
    }


def subscribe(case_id: str) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue()
    _subscribers[case_id].append(queue)
    if case_id in _closed_cases:
        queue.put_nowait(_case_deleted_event(case_id))
    return queue


def unsubscribe(case_id: str, queue: asyncio.Queue) -> None:
    items = _subscribers.get(case_id, [])
    if queue in items:
        items.remove(queue)
    if not items and case_id in _subscribers:
        del _subscribers[case_id]


async def broadcast(case_id: str, event: dict) -> None:
    for queue in list(_subscribers.get(case_id, [])):
        await queue.put(event)


def close_case_streams(case_id: str) -> None:
    """Tell current subscribers the case is being deleted, clearing queued payloads first."""
    _closed_cases.add(case_id)
    for cancellation in list(_chat_stream_cancellations.get(case_id, set())):
        cancellation.set()
    terminal = _case_deleted_event(case_id)
    for queue in list(_subscribers.get(case_id, [])):
        while not queue.empty():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        queue.put_nowait(terminal)


def case_streams_closed(case_id: str) -> bool:
    return case_id in _closed_cases


def register_chat_stream(case_id: str) -> asyncio.Event:
    cancellation = asyncio.Event()
    _chat_stream_cancellations[case_id].add(cancellation)
    if case_id in _closed_cases:
        cancellation.set()
    return cancellation


def unregister_chat_stream(case_id: str, cancellation: asyncio.Event) -> None:
    active = _chat_stream_cancellations.get(case_id)
    if active is None:
        return
    active.discard(cancellation)
    if not active:
        del _chat_stream_cancellations[case_id]
