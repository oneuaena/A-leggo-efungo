"""Regression tests for intake isolation, gate/close fallback, and API payload safety."""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlmodel import select

from app.agents.base import RunContext
from app.agents.loop import tool_schemas
from app.db import session as open_session
from app.llm_client import LLMClient, LLMError, LLMTurn, ToolCall, parse_completion
from app.models import ActionItem, AgentTask, Case
from app.services.dossier import open_major_challenges
from app.services.roster import ensure_builtins, resolve_definition
from app.tools.registry import ToolContext, execute_tool
from tests.fake_model import _called, _payloads, _task_kind, respond
from tests.harness import open_demo, running_app, use_real_llm, wait_status

pytestmark = pytest.mark.asyncio


async def _wait_task(case_id: str, kind: str, statuses: set[str]):
    last = None
    for _ in range(60):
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


async def test_failed_intake_never_runs_downstream_pipeline(tmp_path):
    async def fail_after_dispatch(self, messages, **kwargs):
        del self
        if _task_kind(messages) == "efango_intake":
            if "dispatch_pipeline" not in _called(messages):
                return LLMTurn(
                    tool_calls=[ToolCall(id="d1", name="dispatch_pipeline", arguments={"wave": "first"})]
                )
            raise LLMError("建档模型在收口前失败")
        return respond(messages, kwargs.get("tools"))

    async with running_app(tmp_path / "fail-intake.db") as client:
        LLMClient.complete_with_tools = fail_after_dispatch
        case_id = await open_demo(client)
        intake_task = await _wait_task(case_id, "efango_intake", {"failed"})
        assert intake_task.status == "failed"
        await asyncio.sleep(0.3)
        with open_session() as db:
            tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
        downstream = [row for row in tasks if row.id != intake_task.id]
        assert len(downstream) == 6
        for row in downstream:
            assert row.status == "suspended"
            assert row.progress == 0
            assert row.output_ref == ""
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        assert any(item.get("proactive") and "没有出具" in item["body"] for item in messages)
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


async def test_dispatch_pipeline_is_idempotent(tmp_path):
    seen_next_tasks: list[str] = []

    async def double_dispatch(self, messages, **kwargs):
        del self
        if _task_kind(messages) == "efango_intake":
            called = _called(messages)
            count = sum(1 for name in called if name == "dispatch_pipeline")
            if count < 2:
                return LLMTurn(
                    tool_calls=[ToolCall(id=f"dp_{count}", name="dispatch_pipeline", arguments={"wave": "first"})]
                )
            for item in _payloads(messages):
                if item.get("next_task"):
                    seen_next_tasks.append(item["next_task"])
            return LLMTurn(
                content=json.dumps({"next_task": seen_next_tasks[-1], "start_team": True}, ensure_ascii=False)
            )
        return respond(messages, kwargs.get("tools"))

    async with running_app(tmp_path / "idem-wave.db") as client:
        LLMClient.complete_with_tools = double_dispatch
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        assert len(seen_next_tasks) == 2
        assert seen_next_tasks[0] == seen_next_tasks[1]
        with open_session() as db:
            tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
        fact_tasks = [row for row in tasks if row.task_kind == "fact_sorting"]
        assert len(fact_tasks) == 1


async def test_intake_tight_tools_and_dispatch_errors(tmp_path):
    async with running_app(tmp_path / "intake-tools.db") as client:
        created = await client.post("/api/cases", json={"title": "收紧建档工具", "summary": ""})
        case_id = created.json()["id"]
        with open_session() as db:
            ensure_builtins(db)
            case = db.get(Case, case_id)
            defn = resolve_definition(db, case_id, "efango")
            assert case is not None and defn is not None
            intake_task = AgentTask(
                id="intake-dummy",
                case_id=case_id,
                agent_id="efango",
                task_kind="efango_intake",
                status="running",
            )
            ctx = RunContext(db, case, intake_task, defn, lambda _tid: None)
            names = [item["function"]["name"] for item in tool_schemas(ctx, {})]
            assert "dispatch_pipeline" in names
            assert {"spawn_agent", "dispatch_task", "disable_agent", "create_action_item"}.isdisjoint(names)
            blocked_dispatch = execute_tool(
                ctx.tools,
                "dispatch_task",
                {"target_slug": "evidence", "mandate": "不应在建档阶段单独派发", "task_kind": "fact_sorting"},
            )
            assert blocked_dispatch["ok"] is False
            blocked_spawn = execute_tool(
                ctx.tools,
                "spawn_agent",
                {"name": "额外专员", "role": "测试", "mandate": "不应在建档阶段创建", "tool_allowlist": ["list_facts"]},
            )
            assert blocked_spawn["ok"] is False

            gate_ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="efango",
                allowlist=list(defn.tool_allowlist or []),
                enqueue=lambda _tid: None,
                task_kind="efango_gate",
                display_name="Efango",
                task_id="gate-dummy",
            )
            miss = execute_tool(
                gate_ctx,
                "dispatch_task",
                {"target_slug": "nonexistent_bot", "mandate": "派给不存在的目标", "task_kind": "specialist_work"},
            )
            assert miss["ok"] is False
            assert {"efango", "evidence", "research", "adversarial", "review"} <= set(miss["active_slugs"])


async def test_gate_invalid_specialist_task_still_reaches_waiting_user(tmp_path):
    async def bogus_specialist_id(self, messages, **kwargs):
        del self
        if _task_kind(messages) == "efango_gate":
            return LLMTurn(
                content=json.dumps(
                    {
                        "passed": False,
                        "needs_user": True,
                        "specialist_task": "not-a-real-task-id",
                        "plan_markdown": "",
                        "application_markdown": "",
                    },
                    ensure_ascii=False,
                )
            )
        return respond(messages, kwargs.get("tools"))

    async with running_app(tmp_path / "bad-spec-id.db") as client:
        LLMClient.complete_with_tools = bogus_specialist_id
        case_id = await open_demo(client)
        detail = await wait_status(client, case_id, "waiting_user")
        assert any(item["status"] == "open" for item in detail["actions"])


async def test_gate_failed_specialist_unblocks_close_to_waiting_user(tmp_path):
    async def fail_specialist(self, messages, **kwargs):
        del self
        if _task_kind(messages) == "specialist_work":
            raise LLMError("增补专员失败")
        return respond(messages, kwargs.get("tools"))

    async with running_app(tmp_path / "fail-spec.db") as client:
        LLMClient.complete_with_tools = fail_specialist
        case_id = await open_demo(client)
        detail = await wait_status(client, case_id, "waiting_user")
        assert any(item["status"] == "open" for item in detail["actions"])
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert any(item["action"] == "specialist_failed_close_unblocked" for item in audit)


async def test_gate_blocks_premature_waiting_user(tmp_path):
    async with running_app(tmp_path / "gate-status.db") as client:
        created = await client.post("/api/cases", json={"title": "门禁状态保护", "summary": ""})
        case_id = created.json()["id"]
        with open_session() as db:
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="efango",
                allowlist=["set_case_status"],
                enqueue=lambda _tid: None,
                task_kind="efango_gate",
                display_name="Efango",
                task_id="gate-1",
            )
            res = execute_tool(ctx, "set_case_status", {"status": "waiting_user"})
            assert res["ok"] is False
            case = db.get(Case, case_id)
            assert case is not None and case.status == "intake"


async def test_closing_http_payload_omits_tool_choice_without_tools(monkeypatch):
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"next_task": "ok", "start_team": true}'},
                    }
                ]
            }

    class Client:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json, headers):
            del url, headers
            captured["payload"] = json
            return Response()

    use_real_llm()
    monkeypatch.setattr("app.llm_client.httpx.AsyncClient", Client)
    monkeypatch.setenv("LLM_API_KEY", "unit-test-not-a-real-key")
    turn = await LLMClient().complete_with_tools(
        [{"role": "user", "content": "只返回一个 JSON 对象"}],
        temperature=0.1,
        max_tokens=4096,
        tools=None,
        tool_choice="none",
        response_format={"type": "json_object"},
    )
    assert turn.content == '{"next_task": "ok", "start_team": true}'
    assert "tools" not in captured["payload"]
    assert "tool_choice" not in captured["payload"]
    assert captured["payload"]["response_format"] == {"type": "json_object"}
    assert captured["payload"]["thinking"] == {"type": "disabled"}


async def test_length_with_partial_content_fails_without_retry():
    with pytest.raises(LLMError, match="finish_reason=length"):
        parse_completion(
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"passed": tr'},
                    }
                ]
            }
        )


async def test_post_war_room_addresses_multiple_challenges(tmp_path):
    async with running_app(tmp_path / "multi-addr.db") as client:
        created = await client.post("/api/cases", json={"title": "批量撤回质疑", "summary": ""})
        case_id = created.json()["id"]
        with open_session() as db:
            adv_ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="adversarial",
                allowlist=["post_war_room"],
                enqueue=lambda _tid: None,
                task_kind="adversarial",
                display_name="对抗专员",
                task_id="adv-1",
            )
            c1 = execute_tool(
                adv_ctx,
                "post_war_room",
                {"body": "质疑一：缺考勤", "disagreement": True, "disagreement_tag": "no_attendance"},
            )
            c2 = execute_tool(
                adv_ctx,
                "post_war_room",
                {"body": "质疑二：缺排班", "disagreement": True, "disagreement_tag": "no_management"},
            )
            assert c1["ok"] is True and c2["ok"] is True
            assert len(open_major_challenges(db, case_id)) == 2

            close_res = execute_tool(
                adv_ctx,
                "post_war_room",
                {
                    "body": "第三方考勤及排班材料已补齐，两条质疑一并撤回。",
                    "disagreement": False,
                    "addresses_message_ids": [c1["id"], c2["id"]],
                },
            )
            assert close_res["ok"] is True
            assert close_res["addressed_ids"] == [c1["id"], c2["id"]]
            assert open_major_challenges(db, case_id) == []


async def test_create_action_item_avoids_colliding_on_file_action_kind(tmp_path):
    async with running_app(tmp_path / "action-kind.db") as client:
        created = await client.post("/api/cases", json={"title": "待办去重保护", "summary": ""})
        case_id = created.json()["id"]
        with open_session() as db:
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="efango",
                allowlist=["create_action_item"],
                enqueue=lambda _tid: None,
                task_kind="efango_close",
                display_name="Efango",
                task_id="close-1",
            )
            first = execute_tool(
                ctx,
                "create_action_item",
                {"action_kind": "file", "title": "补充六月银行回单", "detail": "需要 2026-06 付款回单"},
            )
            second = execute_tool(
                ctx,
                "create_action_item",
                {"action_kind": "file", "title": "补充门店考勤记录", "detail": "需要考勤打卡导出"},
            )
            dup = execute_tool(
                ctx,
                "create_action_item",
                {"action_kind": "file", "title": "补充六月银行回单", "detail": "重复调用"},
            )
            assert first["ok"] is True and first["skipped"] is False
            assert second["ok"] is True and second["skipped"] is False
            assert first["id"] != second["id"]
            assert dup["ok"] is True and dup["skipped"] is True and "reason" in dup
            open_rows = db.exec(
                select(ActionItem).where(ActionItem.case_id == case_id, ActionItem.status == "open")
            ).all()
            assert len(open_rows) == 2
            assert all(row.required_kind == "file" for row in open_rows)
