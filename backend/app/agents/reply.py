"""Direct answers when the user addresses a specialist."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop


async def run_direct_reply(ctx: RunContext) -> None:
    result = await run_model_loop(ctx, {"question": ctx.task.input_ref})
    if not isinstance(result, dict):
        result = {"replied": True}
    result.setdefault("replied", True)
    ctx.set_output(result)
