"""Bot-created delegation and group chat remain bounded and case-scoped."""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.db import get_engine
from app.models import AgentDefinition, AgentTask, Case, Evidence, LegalCitation
from app.services.bot_groups import archive_bot_group, group_messages_and_tasks, post_bot_group_message, restore_bot_group
from app.tools.registry import ToolContext, execute_tool
from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def test_bot_can_create_scoped_child_and_one_shot_group(tmp_path):
    async with running_app(tmp_path / "bot-collaboration.db") as client:
        created = await client.post("/api/cases", json={"title": "Bot 协作", "summary": ""})
        assert created.status_code == 200, created.text
        case_id = created.json()["id"]
        queued: list[str] = []

        with Session(get_engine()) as db:
            parent = db.exec(
                select(AgentDefinition).where(
                    AgentDefinition.slug == "research",
                    AgentDefinition.origin == "builtin",
                )
            ).first()
            assert parent is not None
            parent.tool_denylist = ["search_statutes"]
            db.add(parent)
            db.commit()

            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="research",
                allowlist=["create_subbot", "create_bot_group"],
                enqueue=queued.append,
                task_kind="legal_research",
                display_name="研究专员",
            )
            child = execute_tool(
                ctx,
                "create_subbot",
                {
                    "name": "时效核对专员",
                    "role": "核对时效材料",
                    "mandate": "只核对本案的时效事实与材料缺口。",
                    "tool_allowlist": ["search_statutes", "write_fact_node", "create_subbot"],
                },
            )
            assert child["ok"] is True
            assert child["tool_allowlist"] == ["create_subbot"]
            assert set(child["stripped_tools"]) == {"search_statutes", "write_fact_node"}
            child_task = db.get(AgentTask, child["task_id"])
            child_definition = db.exec(
                select(AgentDefinition).where(
                    AgentDefinition.case_id == case_id,
                    AgentDefinition.slug == child["slug"],
                )
            ).first()
            assert child_task is not None and child_task.agent_id == child["slug"]
            assert child_definition is not None and child_definition.created_by == "research"
            assert child_definition.tool_denylist == ["search_statutes"]
            assert child_task.id in queued

            grandchild_ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug=child["slug"],
                allowlist=child["tool_allowlist"],
                enqueue=queued.append,
                task_kind="specialist_work",
                display_name=child["display_name"],
            )
            grandchild = execute_tool(
                grandchild_ctx,
                "create_subbot",
                {
                    "name": "二层核对专员",
                    "role": "窄范围核对",
                    "mandate": "核对一个独立的小问题。",
                    "tool_allowlist": ["create_subbot"],
                },
            )
            assert grandchild["ok"] is True
            assert grandchild["tool_allowlist"] == []

            group = execute_tool(
                ctx,
                "create_bot_group",
                {
                    "name": "法规与证据核对",
                    "purpose": "检查欠薪证据与适用法条是否相符。",
                    "member_slugs": ["evidence", "adversarial"],
                    "initial_message": "请各自指出一项需要核实的证据或法规问题。",
                },
            )
            assert group["ok"] is True
            assert group["group"]["created_by"] == "research"
            assert group["group"]["created_by_name"] == "研究专员"
            assert set(group["group"]["member_slugs"]) == {"research", "evidence", "adversarial"}
            assert {task["agent_id"] for task in group["tasks"]} == {"evidence", "adversarial"}
            assert all(task["trigger_message_id"] == group["initial_message"]["id"] for task in group["tasks"])
            assert all(task["id"] in queued for task in group["tasks"])

            running_reply = db.get(AgentTask, group["tasks"][0]["id"])
            assert running_reply is not None
            running_reply.status = "running"
            db.add(running_reply)
            db.commit()
            archived = archive_bot_group(db, case_id, group["group"]["id"])
            assert archived["ok"] is True
            assert db.get(AgentTask, running_reply.id).status == "suspended"
            restored = restore_bot_group(db, case_id, group["group"]["id"])
            assert restored["ok"] is True
            late_reply = post_bot_group_message(
                db,
                case_id=case_id,
                group_id=group["group"]["id"],
                sender="evidence",
                sender_name="证据专员",
                body="不应发布的迟到回复",
                addresses_message_id=group["initial_message"]["id"],
                expected_generation=0,
            )
            assert late_reply["ok"] is False
            messages = group_messages_and_tasks(db, case_id, group["group"]["id"])
            assert all(message["body"] != "不应发布的迟到回复" for message in messages["messages"])


async def test_region_change_invalidates_deliverables_and_requires_full_wave(tmp_path):
    async with running_app(tmp_path / "region-reanalysis.db") as client:
        created = await client.post("/api/cases", json={"title": "地点变更", "summary": ""})
        assert created.status_code == 200, created.text
        case_id = created.json()["id"]
        with Session(get_engine()) as db:
            case = db.get(Case, case_id)
            assert case is not None
            case.status = "approved"
            case.plan_markdown = "旧地点方案"
            case.application_markdown = "旧地点申请书"
            db.add(case)
            db.add(
                Evidence(
                    id=f"evidence-{case_id}",
                    case_id=case_id,
                    filename="工资流水.md",
                    raw_text="2026年1月至3月工资未支付。",
                    source_kind="user_upload",
                )
            )
            db.add(
                LegalCitation(
                    id=f"citation-{case_id}",
                    case_id=case_id,
                    region_code="UNSET",
                    statute_name="测试法规",
                    article_no="第一条",
                    text="旧地点法规文本",
                    source="old-region-law",
                    conclusion="旧地点结论",
                )
            )
            db.commit()

        changed = await client.patch(f"/api/cases/{case_id}/region", json={"region_code": "GD"})
        assert changed.status_code == 200, changed.text
        assert changed.json()["region_reanalysis_required"] is True
        assert changed.json()["deliverables_ready"] is False
        detail = await client.get(f"/api/cases/{case_id}")
        citation = detail.json()["citations"][0]
        assert citation["is_current_region"] is False
        assert citation["needs_verification"] is True
        assert "地点已变更" in citation["conclusion"]
        with Session(get_engine()) as db:
            invalidated_case = db.get(Case, case_id)
            assert invalidated_case is not None
            assert invalidated_case.plan_markdown is None
            assert invalidated_case.application_markdown is None
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409
        assert (await client.get(f"/api/cases/{case_id}/deliverables/export")).status_code == 409

        with Session(get_engine()) as db:
            active_reply = AgentTask(
                id=f"active-reply-{case_id}",
                case_id=case_id,
                agent_id="research",
                status="running",
                task_kind="user_reply",
                input_ref="核对一下最新地点适用的法规",
            )
            db.add(active_reply)
            db.commit()
        blocked_start = await client.post(f"/api/cases/{case_id}/start")
        assert blocked_start.status_code == 409
        still_pending = await client.get(f"/api/cases/{case_id}")
        assert still_pending.json()["region_reanalysis_required"] is True
        assert still_pending.json()["status"] == "intake"

        with Session(get_engine()) as db:
            active_reply = db.get(AgentTask, f"active-reply-{case_id}")
            assert active_reply is not None
            active_reply.status = "done"
            db.add(active_reply)
            db.commit()
        started = await client.post(f"/api/cases/{case_id}/start")
        assert started.status_code == 200, started.text
        assert started.json()["region_reanalysis_required"] is False
        with Session(get_engine()) as db:
            kinds = {
                task.task_kind
                for task in db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
            }
            assert {"fact_sorting", "legal_research", "review"}.issubset(kinds)

