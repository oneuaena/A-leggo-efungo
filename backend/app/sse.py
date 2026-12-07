"""In-memory fan-out. The durable copy always lives in DomainEvent first."""

from __future__ import annotations

import asyncio
from collections import defaultdict

_subscribers: dict[str, list[asyncio.Queue]] = defaultdict(list)


def subscribe(case_id: str) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue()
    _subscribers[case_id].append(queue)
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
