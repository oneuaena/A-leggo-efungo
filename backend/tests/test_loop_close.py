"""The last model round must stop calling tools and return JSON."""

import asyncio
import json
from uuid import uuid4

import pytest
from sqlmodel import select

from app.agents.loop import MAX_MODEL_ROUNDS
from app.clock import now_iso
from app.db import session as open_session
from app.llm_client import LLMClient, LLMTurn, ToolCall, parse_completion
from app.models import AgentTask, Case, Evidence
from app.tools.registry import ToolContext, execute_tool
from tests.harness import open_demo, running_app

pytestmark = pytest.mark.asyncio


def _forced(kwargs: dict) -> bool:
    return kwargs.get("tool_choice") == "none" or not kwargs.get("tools")


async def _wait_task(case_id: str, kind: str, statuses: set[str]):
    last = None
    for _ in range(50):
        with open_session() as db:
            rows = db.exec(
                select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.task_kind == kind)
            ).all()
            if rows:
                last = max(rows, key=lambda row: row.created_at)
                if last.status in statuses:
                    return last
        await asyncio.sleep(0.1)
    raise AssertionError(None if last is None else last.status)


def _json_instruction(messages: list[dict]) -> str:
    return "\n".join(
        item.get("content") or ""
        for item in messages
        if isinstance(item, dict) and item.get("role") in {"system", "user"}
    )


async def test_tool_only_model_closes_on_the_last_round(tmp_path):
    seen: list[dict] = []

    async def only_tools(self, messages, **kwargs):
        del self
        seen.append({"messages": messages, **kwargs})
        if _forced(kwargs):
            return LLMTurn(content=json.dumps({"next_task": "forced-close", "start_team": False}, ensure_ascii=False))
        return LLMTurn(tool_calls=[ToolCall(id=f"c{len(seen)}", name="list_facts", arguments={})])

    async with running_app(tmp_path / "force-close.db") as client:
        LLMClient.complete_with_tools = only_tools
        case_id = await open_demo(client)
        task = await _wait_task(case_id, "efango_intake", {"done"})
        recorded = json.loads(task.output_ref)
        assert recorded["next_task"] == "forced-close"
        assert recorded["start_team"] is False
        assert len(seen) == MAX_MODEL_ROUNDS
        assert all(not _forced(item) for item in seen[:-1])
        last = seen[-1]
        assert last.get("tool_choice") == "none"
        assert not last.get("tools")
        assert last["response_format"] == {"type": "json_object"}
        assert "json_schema" not in last["response_format"]
        instruction = _json_instruction(last["messages"])
        assert "只返回一个 JSON 对象" in instruction
        assert "next_task" in instruction and "start_team" in instruction
        assert last["max_tokens"] >= 4096
        assert last["max_tokens"] >= seen[0]["max_tokens"] >= 4096
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


async def test_whitespace_stop_close_fails_and_does_not_draft(tmp_path):
    """A single space with finish_reason=stop is an empty close, not a draft."""
    seen: list[dict] = []

    async def space_on_close(self, messages, **kwargs):
        del self, messages
        seen.append(kwargs)
        if _forced(kwargs):
            return parse_completion(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": " "},
                        }
                    ]
                }
            )
        return LLMTurn(tool_calls=[ToolCall(id=f"c{len(seen)}", name="list_facts", arguments={})])

    async with running_app(tmp_path / "space-close.db") as client:
        LLMClient.complete_with_tools = space_on_close
        case_id = await open_demo(client)
        task = await _wait_task(case_id, "efango_intake", {"failed"})
        assert task.status == "failed"
        assert sum(1 for item in seen if _forced(item)) == 1
        notes = None
        for _ in range(40):
            messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
            notes = [item for item in messages if item.get("proactive") and "没有出具" in item["body"]]
            if notes:
                break
            await asyncio.sleep(0.1)
        assert notes
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["deliverables_ready"] is False
        assert detail["status"] != "approved"
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


async def test_forced_close_without_json_fails_and_notifies(tmp_path):
    seen: list[dict] = []

    async def never_json(self, messages, **kwargs):
        del self, messages
        seen.append(kwargs)
        if _forced(kwargs):
            return LLMTurn(content="still not json")
        return LLMTurn(tool_calls=[ToolCall(id=f"c{len(seen)}", name="list_facts", arguments={})])

    async with running_app(tmp_path / "no-json.db") as client:
        LLMClient.complete_with_tools = never_json
        case_id = await open_demo(client)
        task = await _wait_task(case_id, "efango_intake", {"failed"})
        assert task.status == "failed"
        assert seen and _forced(seen[-1])
        notes = None
        for _ in range(40):
            messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
            notes = [item for item in messages if item.get("proactive") and "没有出具" in item["body"]]
            if notes:
                break
            await asyncio.sleep(0.1)
        assert notes
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["deliverables_ready"] is False
        assert detail["status"] != "approved"
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


async def test_parse_evidence_does_not_present_keyword_attendance_as_fact(tmp_path):
    async with running_app(tmp_path / "parse.db"):
        with open_session() as db:
            case = Case(
                id=str(uuid4()),
                title="解析",
                status="analyzing",
                lifecycle_stage="研究与证据分析",
                created_at=now_iso(),
                updated_at=now_iso(),
            )
            db.add(case)
            db.add(
                Evidence(
                    id=str(uuid4()),
                    case_id=case.id,
                    filename="note.md",
                    raw_text="2026-03-02 上班打卡 09:02\n主管说按我排班。",
                    source_kind="user_upload",
                    created_at=now_iso(),
                )
            )
            db.commit()
            parsed = execute_tool(
                ToolContext(
                    session=db,
                    case_id=case.id,
                    agent_slug="evidence",
                    allowlist=["parse_evidence"],
                    enqueue=lambda _task_id: None,
                    task_kind="evidence_analysis",
                    display_name="证据专员",
                ),
                "parse_evidence",
                {},
            )
        assert parsed["ok"] is True
        assert "has_attendance" not in parsed
        assert "has_management" not in parsed
