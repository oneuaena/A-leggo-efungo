"""Spawned specialist. Same tool loop, with only the tools it was granted."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop


async def run_spawned(ctx: RunContext) -> None:
    if ctx.task.task_kind.endswith("user_reply"):
        result = await run_model_loop(ctx, {"question": ctx.task.input_ref})
        ctx.set_output(result if isinstance(result, dict) else {"replied": True})
        return
    result = await run_model_loop(ctx, {"mandate": ctx.task.input_ref or ctx.definition.role})
    if "mandate" not in result:
        result["mandate"] = ctx.task.input_ref or ctx.definition.role
    if "statute_ids" not in result:
        result["statute_ids"] = []
    ctx.set_output(result)
