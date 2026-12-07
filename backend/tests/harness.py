"""Test app lifecycle. The fake model lives only in this package."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

import httpx

from app.db import reset_engine
from app.llm_client import LLMClient


async def fake_complete_with_tools(self, messages, **kwargs):
    del self
    from tests.fake_model import respond

    return respond(messages, kwargs.get("tools"))


_ORIGINAL_COMPLETE = LLMClient.complete
_ORIGINAL_WITH_TOOLS = LLMClient.complete_with_tools


def use_fake_llm() -> None:
    LLMClient.complete_with_tools = fake_complete_with_tools


def use_real_llm() -> None:
    LLMClient.complete = _ORIGINAL_COMPLETE
    LLMClient.complete_with_tools = _ORIGINAL_WITH_TOOLS


@asynccontextmanager
async def running_app(db_path, *, fake_llm: bool = True):
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["LLM_API_KEY"] = ""
    os.environ["WAITING_REMINDER_SECONDS"] = "86400"
    reset_engine()
    if fake_llm:
        use_fake_llm()
    else:
        use_real_llm()
    from app.main import create_app

    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


async def wait_status(client: httpx.AsyncClient, case_id: str, status: str, timeout: float = 40):
    import asyncio

    last = None
    for _ in range(int(timeout * 10)):
        response = await client.get(f"/api/cases/{case_id}")
        response.raise_for_status()
        last = response.json()
        if last["status"] == status:
            return last
        await asyncio.sleep(0.1)
    audit = (await client.get(f"/api/cases/{case_id}/audit")).json()
    failed = [row for row in audit["entries"] if row["action"] in {"task_failed", "tool_error", "task_suspended"}]
    raise AssertionError(f"wanted {status}, last={None if last is None else last.get('status')} failed={failed[:4]}")


async def open_demo(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/cases/demo")
    response.raise_for_status()
    return response.json()["id"]
