"""Bot-created delegation and group chat remain bounded and case-scoped."""

from __future__ import annotations

import json

import pytest
from sqlmodel import Session, select

from app.db import get_engine
from app.models import AgentDefinition, AgentTask, BotGroup, Case, Evidence, LegalCitation
from app.services.bot_groups import archive_bot_group, group_messages_and_tasks, post_bot_group_message, restore_bot_group
from app.services.roster import disable_agent, slugify, spawn_agent
from app.services.tasks import add_task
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


async def test_subbot_and_initial_task_roll_back_together(tmp_path, monkeypatch):
    async with running_app(tmp_path / "atomic-subbot.db") as client:
        created = await client.post("/api/cases", json={"title": "原子创建子 Bot", "summary": ""})
        case_id = created.json()["id"]

        def fail_task(*_args, **_kwargs):
            raise RuntimeError("simulated task insert failure")

        monkeypatch.setattr("app.services.roster.add_task", fail_task)
        child_slug = slugify("原子创建测试专员")
        with Session(get_engine()) as db:
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="research",
                allowlist=["create_subbot"],
                enqueue=lambda _task_id: None,
                task_kind="legal_research",
                display_name="研究专员",
            )
            result = execute_tool(
                ctx,
                "create_subbot",
                {
                    "name": "原子创建测试专员",
                    "role": "模拟事务失败",
                    "mandate": "用于确认 Bot 记录与初始任务同时回滚。",
                    "tool_allowlist": ["list_facts"],
                },
            )
            assert result["ok"] is False

        with Session(get_engine()) as db:
            assert db.exec(
                select(AgentDefinition).where(
                    AgentDefinition.case_id == case_id,
                    AgentDefinition.slug == child_slug,
                )
            ).first() is None
            assert db.exec(
                select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.agent_id == child_slug)
            ).all() == []


async def test_disabling_parent_stops_descendants_and_their_work(tmp_path):
    async with running_app(tmp_path / "disable-subtree.db") as client:
        created = await client.post("/api/cases", json={"title": "停用 Bot 树", "summary": ""})
        case_id = created.json()["id"]
        with Session(get_engine()) as db:
            root = spawn_agent(
                db,
                case_id=case_id,
                name="团队统筹 Bot",
                role="本案子任务统筹",
                mandate="拆分并管理一个窄范围问题。",
                tool_allowlist=["create_subbot"],
                created_by="user",
            )
            child = spawn_agent(
                db,
                case_id=case_id,
                name="证据核验 Bot",
                role="核验证据",
                mandate="核验本案证据。",
                tool_allowlist=["create_subbot"],
                created_by=root["slug"],
                parent_slug=root["slug"],
            )
            assert root["slug"] != child["slug"]
            group_id = "subbot-lifecycle-group"
            db.add(
                BotGroup(
                    id=group_id,
                    case_id=case_id,
                    name="子 Bot 生命周期",
                    member_slugs=[root["slug"], child["slug"], "evidence"],
                    created_by=root["slug"],
                    status="active",
                )
            )
            child_task = add_task(
                db,
                case_id=case_id,
                agent_id=child["slug"],
                task_kind="specialist_work",
                status="running",
            )
            group_task = add_task(
                db,
                case_id=case_id,
                agent_id="evidence",
                task_kind="group_reply",
                input_ref=json.dumps({"group_id": group_id}),
                status="running",
            )
            close_task = add_task(
                db,
                case_id=case_id,
                agent_id="efango",
                task_kind="efango_close",
                depends_on=[child_task.id],
                status="waiting_dep",
            )

            queued_after_disable: list[str] = []
            disabled = disable_agent(
                db,
                case_id=case_id,
                agent_id=root["id"],
                actor="user",
                enqueue=queued_after_disable.append,
            )
            assert disabled["ok"] is True
            assert disabled["disabled_descendants"] == [child["slug"]]
            assert db.get(AgentTask, child_task.id).status == "suspended"
            assert db.get(AgentTask, group_task.id).status == "suspended"
            assert db.get(AgentTask, close_task.id).status == "queued"
            assert db.get(AgentTask, close_task.id).depends_on == []
            assert close_task.id in queued_after_disable
            group = db.get(BotGroup, group_id)
            assert group.status == "archived"
            assert group.generation == 1
            assert group.member_slugs == ["evidence"]
            for slug in (root["slug"], child["slug"]):
                row = db.exec(
                    select(AgentDefinition).where(
                        AgentDefinition.case_id == case_id,
                        AgentDefinition.slug == slug,
                    )
                ).first()
                assert row is not None and row.status == "disabled" and row.disabled_by == "user"

            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug=child["slug"],
                allowlist=["list_facts"],
                enqueue=lambda _task_id: None,
                task_kind="specialist_work",
                display_name="证据核验 Bot",
            )
            assert execute_tool(ctx, "list_facts", {})["ok"] is False


async def test_legacy_bot_name_stays_reserved_and_suspended_task_cannot_use_tools(tmp_path):
    async with running_app(tmp_path / "legacy-subbot.db") as client:
        created = await client.post("/api/cases", json={"title": "旧版子 Bot", "summary": ""})
        case_id = created.json()["id"]
        with Session(get_engine()) as db:
            first = spawn_agent(
                db,
                case_id=case_id,
                name="历史名称 Bot",
                role="保留标识验证",
                mandate="验证旧 slug 兼容。",
                tool_allowlist=["list_facts"],
                created_by="user",
            )
            row = db.exec(
                select(AgentDefinition).where(
                    AgentDefinition.case_id == case_id,
                    AgentDefinition.slug == first["slug"],
                )
            ).first()
            assert row is not None
            row.slug = "bot"
            row.status = "disabled"
            row.disabled_by = "efango"
            db.add(row)
            db.commit()

            reused = spawn_agent(
                db,
                case_id=case_id,
                name="历史名称 Bot",
                role="重新分派",
                mandate="恢复 Efango 暂停的同名专员。",
                tool_allowlist=["list_facts"],
                created_by="user",
            )
            assert reused["ok"] is True
            assert reused["slug"] == "bot"

            task = add_task(
                db,
                case_id=case_id,
                agent_id="bot",
                task_kind="specialist_work",
                status="suspended",
            )
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="bot",
                allowlist=["list_facts"],
                enqueue=lambda _task_id: None,
                task_kind="specialist_work",
                display_name="历史名称 Bot",
                task_id=task.id,
            )
            denied = execute_tool(ctx, "list_facts", {})
            assert denied["ok"] is False
            assert "任务已停止" in denied["error"]

            row.status = "disabled"
            row.disabled_by = "user"
            db.add(row)
            db.commit()
            blocked = spawn_agent(
                db,
                case_id=case_id,
                name="历史名称 Bot",
                role="用户停用后不可自动恢复",
                mandate="验证停用边界。",
                tool_allowlist=["list_facts"],
                created_by="efango",
            )
            assert blocked["ok"] is False
            assert blocked["reason"] == "该专员已被用户停用，本版不能重新启用"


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
        # The gate stays closed while the queued full wave is still running.
        assert started.json()["region_reanalysis_required"] is True
        with Session(get_engine()) as db:
            kinds = {
                task.task_kind
                for task in db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
            }
            assert {"fact_sorting", "legal_research", "review"}.issubset(kinds)

