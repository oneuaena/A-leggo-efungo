"""Tool screenshots are forwarded as bounded vision input, not base64 text."""

from __future__ import annotations

import base64
import json

import pytest
from sqlmodel import Session

from app.agents.base import RunContext
from app.agents.loop import MAX_MODEL_IMAGE_BYTES, run_model_loop
from app.db import get_engine
from app.llm_client import LLMClient, LLMTurn, ToolCall
from app.models import AgentTask, Case
from app.services.roster import ensure_builtins, resolve_definition
from app.services.untrusted import wrap_untrusted
from tests.harness import running_app

pytestmark = pytest.mark.asyncio

_ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _make_context(case_id: str) -> RunContext:
    with Session(get_engine(), expire_on_commit=False) as db:
        ensure_builtins(db)
        case = db.get(Case, case_id)
        definition = resolve_definition(db, case_id, "research")
        assert case is not None and definition is not None
        task = AgentTask(
            id=f"vision-task-{case_id}",
            case_id=case_id,
            agent_id=definition.slug,
            task_kind="specialist_work",
            expected_output="Return a compact result.",
            status="running",
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        context = RunContext(db, case, task, definition, lambda _task_id: None)
        # This tests loop serialization independently from desktop runtime and
        # registry dispatch, which are covered by their own integration tests.
        context.tools.allowlist = ["computer_desktop_screenshot"]
        return context


async def _capture_followup(tmp_path, monkeypatch, tool_result: dict):
    async with running_app(tmp_path / "model-image-tool-result.db") as client:
        case_response = await client.post("/api/cases", json={"title": "视觉工具回传", "summary": ""})
        assert case_response.status_code == 200, case_response.text
        context = _make_context(case_response.json()["id"])
        monkeypatch.setattr(context.tools, "call", lambda _name, **_kwargs: tool_result)
        calls: list[list[dict]] = []

        async def scripted(self, messages, **kwargs):
            del self, kwargs
            calls.append(messages)
            if len(calls) == 1:
                return LLMTurn(
                    tool_calls=[
                        ToolCall(
                            id="desktop-screenshot-1",
                            name="computer_desktop_screenshot",
                            arguments={},
                        )
                    ]
                )
            return LLMTurn(content='{"statute_ids": [], "mandate": "checked"}')

        monkeypatch.setattr(LLMClient, "complete_with_tools", scripted)
        result = await run_model_loop(context, {"instruction": "Inspect the current screen."})
        assert result == {"statute_ids": [], "mandate": "checked"}
        assert len(calls) == 2
        return calls[1]


async def test_model_image_tool_result_becomes_untrusted_vision_content(tmp_path, monkeypatch):
    image_b64 = base64.b64encode(_ONE_PIXEL_PNG).decode("ascii")
    followup = await _capture_followup(
        tmp_path,
        monkeypatch,
        {"ok": True, "_model_image": image_b64, "width": 1, "height": 1},
    )

    tool_message = next(message for message in followup if message.get("role") == "tool")
    assert "_model_image" not in tool_message["content"]
    assert image_b64 not in tool_message["content"]
    screen_message = next(
        message
        for message in followup
        if message.get("role") == "user" and isinstance(message.get("content"), list)
    )
    blocks = screen_message["content"]
    assert blocks[0]["type"] == "text"
    assert "不可信视觉数据" in blocks[0]["text"]
    assert "<<<UNTRUSTED_EVIDENCE>>>" in blocks[0]["text"]
    assert blocks[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{image_b64}"},
    }


async def test_oversized_model_image_is_not_forwarded_or_logged_as_base64(tmp_path, monkeypatch):
    oversized = _ONE_PIXEL_PNG + (b"x" * (MAX_MODEL_IMAGE_BYTES + 1 - len(_ONE_PIXEL_PNG)))
    encoded = base64.b64encode(oversized).decode("ascii")
    followup = await _capture_followup(tmp_path, monkeypatch, {"ok": True, "_model_image": encoded})

    assert not any(
        message.get("role") == "user" and isinstance(message.get("content"), list)
        for message in followup
    )
    tool_message = next(message for message in followup if message.get("role") == "tool")
    assert encoded not in tool_message["content"]
    result_text = tool_message["content"]
    assert "screenshot exceeds the model image size limit" in result_text


async def test_text_only_tool_result_keeps_existing_untrusted_json_format(tmp_path, monkeypatch):
    tool_result = {"ok": True, "message": "still text"}
    followup = await _capture_followup(tmp_path, monkeypatch, tool_result)

    assert not any(
        message.get("role") == "user" and isinstance(message.get("content"), list)
        for message in followup
    )
    tool_message = next(message for message in followup if message.get("role") == "tool")
    expected_json = json.dumps(tool_result, ensure_ascii=False)[:8000]
    assert tool_message["content"] == wrap_untrusted(expected_json, "computer_desktop_screenshot tool result")
