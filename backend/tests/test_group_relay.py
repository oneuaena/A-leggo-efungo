"""Explicit, bounded Bot handoffs in relay-mode group chats."""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session, select

from app.db import get_engine
from app.models import AgentTask
from app.services.bot_groups import MAX_RELAY_RESPONDERS, handoff_group_reply
from app.tools.registry import ToolContext, execute_tool
from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def test_relay_starts_one_member_and_requires_explicit_handoff(tmp_path):
    async with running_app(tmp_path / "relay-start.db") as client:
        created = await client.post("/api/cases", json={"title": "接力群聊", "summary": ""})
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/bot-groups",
            json={
                "name": "时效复核接力",
                "reply_mode": "relay",
                "member_slugs": ["research", "evidence", "adversarial"],
                "initial_message": "请先核对仲裁时效，并在需要时移交给其他成员。",
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["group"]["reply_mode"] == "relay"
        assert [task["agent_id"] for task in payload["tasks"]] == ["research"]

        with Session(get_engine()) as db:
            source = db.get(AgentTask, payload["tasks"][0]["id"])
            assert source is not None
            source.status = "running"
            db.add(source)
            db.commit()
            tool = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="research",
                allowlist=[],
                enqueue=lambda _task_id: pytest.fail("依赖源任务的接力不应提前入队"),
                task_kind="group_reply",
                display_name="研究专员",
                task_id=source.id,
            )
            result = execute_tool(
                tool,
                "handoff_group_reply",
                {"target_slug": "evidence", "reason": "需要核对原始工资流水。"},
            )
            assert result["ok"] is True
            successor = db.get(AgentTask, result["task"]["id"])
            assert successor is not None
            assert successor.status == "waiting_dep"
            assert successor.depends_on == [source.id]
            details = json.loads(successor.input_ref)
            assert details["visited_slugs"] == ["research", "evidence"]
            assert details["handoff_count"] == 1


async def test_relay_rejects_repeat_and_caps_chain_at_three_members(tmp_path):
    async with running_app(tmp_path / "relay-cap.db") as client:
        created = await client.post("/api/cases", json={"title": "接力上限", "summary": ""})
        case_id = created.json()["id"]
        with Session(get_engine()) as db:
            from app.services.bot_groups import create_bot_group

            queued: list[str] = []
            result = create_bot_group(
                db,
                case_id=case_id,
                name="三人接力",
                reply_mode="relay",
                member_slugs=["research", "evidence", "adversarial", "review"],
                created_by="user",
                initial_message="请逐步核验这个问题。",
                enqueue=queued.append,
            )
            assert result["ok"] is True
            source_id = result["tasks"][0]["id"]
            source = db.get(AgentTask, source_id)
            source.status = "running"
            db.add(source)
            db.commit()

            first = handoff_group_reply(
                db,
                case_id=case_id,
                task_id=source_id,
                sender_slug="research",
                target_slug="evidence",
                reason="请核对原始材料。",
            )
            assert first["ok"] is True
            duplicate = handoff_group_reply(
                db,
                case_id=case_id,
                task_id=source_id,
                sender_slug="research",
                target_slug="adversarial",
                reason="重复移交应被拒绝。",
            )
            assert duplicate["ok"] is False

            second_task = db.get(AgentTask, first["task"]["id"])
            second_task.status = "running"
            db.add(second_task)
            db.commit()
            second = handoff_group_reply(
                db,
                case_id=case_id,
                task_id=second_task.id,
                sender_slug="evidence",
                target_slug="adversarial",
                reason="请从相反角度找风险。",
            )
            assert second["ok"] is True

            third_task = db.get(AgentTask, second["task"]["id"])
            assert third_task is not None
            third_task.status = "running"
            db.add(third_task)
            db.commit()
            third = handoff_group_reply(
                db,
                case_id=case_id,
                task_id=third_task.id,
                sender_slug="adversarial",
                target_slug="review",
                reason="不应再安排第四位成员。",
            )
            assert third["ok"] is False
            assert len(json.loads(third_task.input_ref)["visited_slugs"]) == MAX_RELAY_RESPONDERS


async def test_roundtable_remains_all_members_and_invalid_mode_is_rejected(tmp_path):
    async with running_app(tmp_path / "roundtable-default.db") as client:
        created = await client.post("/api/cases", json={"title": "兼容全员讨论", "summary": ""})
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/bot-groups",
            json={
                "name": "默认讨论",
                "member_slugs": ["research", "evidence", "adversarial"],
                "initial_message": "请各自给出意见。",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["group"]["reply_mode"] == "roundtable"
        assert {task["agent_id"] for task in response.json()["tasks"]} == {
            "research",
            "evidence",
            "adversarial",
        }

        invalid = await client.post(
            f"/api/cases/{case_id}/bot-groups",
            json={"name": "无效模式", "reply_mode": "unbounded", "member_slugs": ["research", "evidence"]},
        )
        assert invalid.status_code == 422
