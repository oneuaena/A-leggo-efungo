"""Bot memories are per-case proposals, not prompt context until user approval."""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.db import get_engine
from app.models import AgentMemory, AgentTask
from app.services.agent_memory import approved_agent_memory
from app.services.tasks import add_task
from app.tools.registry import ToolContext, execute_tool
from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def test_agent_memory_requires_review_and_stays_case_scoped(tmp_path):
    async with running_app(tmp_path / "agent-memory.db") as client:
        first_case = await client.post("/api/cases", json={"title": "记忆案卷一", "summary": ""})
        second_case = await client.post("/api/cases", json={"title": "记忆案卷二", "summary": ""})
        case_id = first_case.json()["id"]
        other_case_id = second_case.json()["id"]
        with Session(get_engine()) as db:
            task = add_task(
                db,
                case_id=case_id,
                agent_id="research",
                task_kind="legal_research",
                status="running",
            )
            context = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="research",
                allowlist=["propose_agent_memory"],
                enqueue=lambda _task_id: None,
                task_kind="legal_research",
                display_name="研究专员",
                task_id=task.id,
            )
            proposed = execute_tool(
                context,
                "propose_agent_memory",
                {"content": "本案事实与地方规定都要按履行地重新核验。"},
            )
            assert proposed["ok"] is True
            assert proposed["memory"]["status"] == "candidate"
            duplicate = execute_tool(
                context,
                "propose_agent_memory",
                {"content": "本案事实与地方规定都要按履行地重新核验。"},
            )
            assert duplicate["duplicate"] is True
            assert approved_agent_memory(db, case_id, "research") == []

        pending = await client.get(f"/api/cases/{case_id}/agent-memories")
        assert pending.status_code == 200
        assert len(pending.json()["memories"]) == 1
        memory_id = pending.json()["memories"][0]["id"]
        with Session(get_engine()) as db:
            source_task = db.get(AgentTask, proposed["memory"]["source_task_id"])
            source_task.status = "done"
            db.add(source_task)
            db.commit()
        reviewed = await client.post(
            f"/api/cases/{case_id}/agent-memories/{memory_id}/review",
            json={"decision": "approve"},
        )
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["memory"]["status"] == "approved"

        with Session(get_engine()) as db:
            approved = approved_agent_memory(db, case_id, "research")
            assert len(approved) == 1
            assert "履行地" in approved[0]["content"]
            assert approved_agent_memory(db, other_case_id, "research") == []
            rows = db.exec(select(AgentMemory).where(AgentMemory.case_id == case_id)).all()
            assert len(rows) == 1
        deleted = await client.delete(f"/api/cases/{case_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_records"]["agent_memories"] == 1


async def test_memory_proposal_requires_the_callers_running_task(tmp_path):
    async with running_app(tmp_path / "agent-memory-task-gate.db") as client:
        created = await client.post("/api/cases", json={"title": "记忆任务门控", "summary": ""})
        case_id = created.json()["id"]
        with Session(get_engine()) as db:
            task = add_task(
                db,
                case_id=case_id,
                agent_id="research",
                task_kind="legal_research",
                status="queued",
            )
            context = ToolContext(
                session=db,
                case_id=case_id,
                agent_slug="research",
                allowlist=["propose_agent_memory"],
                enqueue=lambda _task_id: None,
                task_kind="legal_research",
                display_name="研究专员",
                task_id=task.id,
            )
            result = execute_tool(context, "propose_agent_memory", {"content": "等待任务运行。"})
            assert result["ok"] is False
            assert db.exec(select(AgentMemory).where(AgentMemory.case_id == case_id)).all() == []
