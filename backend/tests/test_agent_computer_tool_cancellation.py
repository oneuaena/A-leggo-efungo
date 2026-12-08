"""Computer tool workers finish before their agent task releases its context."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from app.agents.loop import _call_computer_tool


@pytest.mark.asyncio
async def test_computer_tool_cancellation_waits_for_the_worker_to_exit():
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class Tools:
        def call(self, name: str, **arguments):
            assert name == "computer_shared_export"
            assert arguments == {"workspace_path": "out.bin"}
            started.set()
            release.wait(timeout=2)
            finished.set()
            return {"ok": True}

    context = SimpleNamespace(tools=Tools())
    task = asyncio.create_task(
        _call_computer_tool(context, "computer_shared_export", {"workspace_path": "out.bin"})
    )
    assert await asyncio.to_thread(started.wait, 1)
    task.cancel()
    try:
        await asyncio.sleep(0.02)
        assert not task.done(), "the agent task must not close its context while the worker is live"
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()
