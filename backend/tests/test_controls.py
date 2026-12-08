"""Guards added with the second planning patch: citations, idempotency, stop, SSE gap."""

import asyncio
import json
import os

import pytest
from sqlmodel import select

from app.db import session as open_session
from app.message_bus import notify_user
from app.models import LegalCitation, Message
from app.services.delivery import DeliveryBlocked, generate
from app.services.validation import citations_match_kb, commit_citation
from app.tools.registry import ToolContext, execute_tool
from tests.harness import open_demo, running_app, wait_status

pytestmark = pytest.mark.asyncio


async def test_citation_mismatch_is_not_a_confirmed_source(tmp_path):
    async with running_app(tmp_path / "cite.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        region_code = (await client.get(f"/api/cases/{case_id}")).json()["region_code"]
        with open_session() as db:
            rejected = commit_citation(
                db,
                case_id=case_id,
                raw={
                    "kb_id": "labor-law-50",
                    "statute_name": "中华人民共和国劳动法",
                    "article_no": "第五十条",
                    "text": "这是一段被改写的假条文，不能当作出处。",
                    "conclusion": "不该写入",
                    "needs_verification": False,
                },
            )
            assert rejected["ok"] is False
            stored = db.exec(select(LegalCitation).where(LegalCitation.case_id == case_id)).all()
            assert all("假条文" not in row.text for row in stored)
            planted = LegalCitation(
                id="planted-bad",
                case_id=case_id,
                statute_name="中华人民共和国劳动法",
                article_no="第五十条",
                text="这是一段被改写的假条文，不能当作出处。",
                source="labor-law-50",
                conclusion="伪造",
                needs_verification=False,
                region_code=region_code,
            )
            db.add(planted)
            db.commit()
            assert "不一致" in (citations_match_kb(db, case_id) or "")
            with pytest.raises(DeliveryBlocked, match="不一致"):
                generate(db, case_id)


async def test_resume_does_not_duplicate_notices_or_open_actions(tmp_path):
    async with running_app(tmp_path / "idem.db") as client:
        case_id = await open_demo(client)
        detail = await wait_status(client, case_id, "waiting_user")
        open_before = [item for item in detail["actions"] if item["status"] == "open"]
        kinds = [item["action_kind"] for item in open_before]
        assert kinds
        assert len(kinds) == len(set(kinds))
        with open_session() as db:
            first = notify_user(db, case_id, "请补充同一份材料。", dedupe_key=f"action:{case_id}:no_attendance")
            second = notify_user(db, case_id, "请补充同一份材料。", dedupe_key=f"action:{case_id}:no_attendance")
            assert first.id == second.id
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="efango",
                allowlist=["create_action_item"],
                enqueue=lambda _task_id: None,
                task_kind="efango_close",
                display_name="Efango",
            )
            payload = {
                "action_kind": "no_attendance",
                "title": "请补充考勤或上班打卡记录",
                "detail": "重复创建不应再开一张未完成待办。",
                "required_kind": "file",
            }
            execute_tool(ctx, "create_action_item", payload)
            execute_tool(ctx, "create_action_item", payload)
        again = (await client.get(f"/api/cases/{case_id}")).json()
        open_attendance = [
            item for item in again["actions"] if item["status"] == "open" and item["action_kind"] == "no_attendance"
        ]
        assert len(open_attendance) == 1
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        keyed = [item for item in messages if item.get("dedupe_key") == f"action:{case_id}:no_attendance"]
        assert len(keyed) == 1
        response = await client.post(f"/api/cases/{case_id}/demo/supplement")
        assert response.status_code == 200
        await wait_status(client, case_id, "approved")
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        resumes = [item for item in messages if (item.get("dedupe_key") or "").startswith(f"resume:{case_id}:")]
        assert len(resumes) == 1
        assert "已收下" in resumes[0]["body"]


async def test_round_cap_and_timeout_stop_and_notify(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_WAR_ROOM_MESSAGES", "1")
    async with running_app(tmp_path / "cap.db") as client:
        case_id = await open_demo(client)
        seen = None
        for _ in range(80):
            audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
            if any(item["action"] == "budget_exhausted" for item in audit):
                seen = audit
                break
            await asyncio.sleep(0.1)
        assert seen is not None
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["halted"] is True
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        assert any(item["proactive"] and "停" in item["body"] for item in messages)
        await asyncio.sleep(0.4)
        audit_after = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert sum(1 for item in audit_after if item["action"] == "budget_exhausted") == 1

    import app.event_engine as engine

    original = engine.RUNNERS["evidence"]

    async def slow(ctx):
        del ctx
        await asyncio.sleep(2)

    engine.RUNNERS["evidence"] = slow
    monkeypatch.setenv("MAX_WAR_ROOM_MESSAGES", "160")
    monkeypatch.setenv("TASK_TIMEOUT_SECONDS", "0.2")
    try:
        async with running_app(tmp_path / "timeout.db") as client:
            case_id = await open_demo(client)
            found = False
            for _ in range(80):
                audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
                if any(item["action"] == "task_timeout" for item in audit):
                    found = True
                    break
                await asyncio.sleep(0.1)
            assert found
            messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
            assert any(item["proactive"] and "时限" in item["body"] for item in messages)
            assert (await client.get(f"/api/cases/{case_id}")).json()["halted"] is True
    finally:
        engine.RUNNERS["evidence"] = original


async def test_sse_gap_refetch_then_resubscribe(tmp_path, monkeypatch):
    monkeypatch.setenv("SSE_REPLAY_WINDOW", "1")
    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "0.3")
    async with running_app(tmp_path / "gap.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")

        first = await client.get(f"/api/cases/{case_id}/stream?once=1", headers={"Last-Event-ID": "0"})
        assert first.status_code == 200
        data_line = next(line for line in first.text.splitlines() if line.startswith("data: "))
        gap = json.loads(data_line[len("data: ") :])
        assert gap["event_type"] == "gap"
        assert gap["payload"]["refetch"] == ["case", "messages", "actions", "audit"]
        latest = gap["payload"]["latest_id"]
        assert gap["payload"]["first_available_id"] > gap["payload"]["last_event_id"] + 1
        case = (await client.get(f"/api/cases/{case_id}")).json()
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()
        actions = (await client.get(f"/api/cases/{case_id}/actions")).json()
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()
        assert case["status"] == "waiting_user"
        assert messages["messages"]
        assert actions["actions"]
        assert audit["entries"]
        second = await client.get(f"/api/cases/{case_id}/stream?once=1&last_event_id={latest}")
        assert '"event_type": "caught_up"' in second.text
        assert '"event_type": "gap"' not in second.text


async def test_spawn_without_grant_cannot_use_tools(tmp_path):
    async with running_app(tmp_path / "grant.db") as client:
        created = await client.post("/api/cases", json={"title": "空授权", "summary": ""})
        case_id = created.json()["id"]
        spawned = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "未授权专员",
                "role": "等待授权",
                "mandate": "在 Efango 授予工具之前不能检索法规或写事实。",
                "tool_allowlist": [],
            },
        )
        assert spawned.status_code == 200, spawned.text
        bot = spawned.json()
        assert bot["tool_allowlist"] == []
        with open_session() as db:
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug=bot["slug"],
                allowlist=[],
                denylist=[],
                enqueue=lambda _task_id: None,
                task_kind="specialist_work",
                display_name="未授权专员",
            )
            search = execute_tool(ctx, "search_statutes", {"query": "工资"})
            fact = execute_tool(ctx, "write_fact_node", {"kind": "confirmed_fact", "content": "不该写入"})
            assert search["ok"] is False
            assert fact["ok"] is False
        denied = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "黑名单优先专员",
                "role": "检索被明确拒绝",
                "mandate": "即使写进允许列表，拒绝列表优先。",
                "tool_allowlist": ["search_statutes", "list_facts"],
                "tool_denylist": ["search_statutes"],
            },
        )
        assert denied.status_code == 200
        body = denied.json()
        assert "search_statutes" not in body["tool_allowlist"]
        with open_session() as db:
            ctx = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug=body["slug"],
                allowlist=["search_statutes", "list_facts"],
                denylist=["search_statutes"],
                enqueue=lambda _task_id: None,
                task_kind="specialist_work",
                display_name="黑名单优先专员",
            )
            blocked = execute_tool(ctx, "search_statutes", {"topics": ["wage_arrears"]})
            assert blocked["ok"] is False
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert any(item["action"] == "tool_denied" for item in audit)
        rule = await client.post(
            "/api/strategy-rules",
            json={"title": "不会写进提示词的策略", "body": "这条不能自动进入系统提示词。", "source_case_id": case_id},
        )
        rule_id = rule.json()["id"]
        verified = await client.post(f"/api/strategy-rules/{rule_id}/verify")
        assert verified.json()["status"] == "verified"
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        efango = next(item for item in bots if item["slug"] == "efango")
        assert "不会写进提示词的策略" not in efango["system_prompt"]


async def test_stop_persists(tmp_path):
    async with running_app(tmp_path / "stop.db") as client:
        case_id = await open_demo(client)
        await asyncio.sleep(0.2)
        stopped = await client.post(f"/api/cases/{case_id}/stop")
        assert stopped.status_code == 200
        assert stopped.json()["halted"] is True
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        assert any(item["proactive"] and "停止" in item["body"] for item in messages)
        await asyncio.sleep(0.5)
        again = (await client.get(f"/api/cases/{case_id}")).json()
        assert again["halted"] is True
