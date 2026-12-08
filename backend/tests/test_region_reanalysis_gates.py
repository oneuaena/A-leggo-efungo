from __future__ import annotations

from sqlmodel import Session, select

from app.db import get_engine
from app.clock import now_iso
from app.event_engine import _finish_region_reanalysis
from app.models import AgentTask, BotGroup, Case, Evidence, LegalCitation, Message
from tests.harness import running_app


async def _create_case_with_region_recheck(client, *, case_id_suffix: str = "") -> str:
    created = await client.post("/api/cases", json={"title": f"地点重检{case_id_suffix}", "summary": ""})
    assert created.status_code == 200, created.text
    case_id = created.json()["id"]
    with Session(get_engine()) as db:
        case = db.get(Case, case_id)
        assert case is not None
        case.status = "approved"
        case.plan_markdown = "旧地点方案"
        db.add(case)
        db.add(
            Evidence(
                id=f"evidence-{case_id}",
                case_id=case_id,
                filename="劳动材料.md",
                raw_text="工资尚未支付。",
                source_kind="user_upload",
            )
        )
        db.add(
            LegalCitation(
                id=f"citation-{case_id}",
                case_id=case_id,
                region_code="UNSET",
                statute_name="旧地点法规",
                article_no="第一条",
                text="旧地点引文。",
                source="test",
                conclusion="旧地点结论",
            )
        )
        db.commit()
    changed = await client.patch(f"/api/cases/{case_id}/region", json={"region_code": "GD"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["region_reanalysis_required"] is True
    return case_id


async def test_region_gate_blocks_chat_and_bot_groups_and_suspends_old_group_replies(tmp_path, monkeypatch):
    monkeypatch.setattr("app.event_engine.EventEngine.enqueue_task", lambda _self, _task_id: None)
    async with running_app(tmp_path / "region-chat-gates.db") as client:
        monkeypatch.setenv("LLM_API_KEY", "unit-test-key")
        case_id = await _create_case_with_region_recheck(client)
        with Session(get_engine()) as db:
            db.add(
                BotGroup(
                    id=f"group-{case_id}",
                    case_id=case_id,
                    name="地点复核群",
                    member_slugs=["evidence", "research"],
                    created_by="user",
                    status="active",
                )
            )
            for status in ("queued", "running"):
                db.add(
                    AgentTask(
                        id=f"group-task-{status}-{case_id}",
                        case_id=case_id,
                        agent_id="research",
                        task_kind="group_reply",
                        status=status,
                    )
                )
            db.commit()

        # Region change must retire replies that could have started under the old location.
        changed_again = await client.patch(f"/api/cases/{case_id}/region", json={"region_code": "440300"})
        assert changed_again.status_code == 200, changed_again.text
        with Session(get_engine()) as db:
            assert db.get(AgentTask, f"group-task-queued-{case_id}").status == "suspended"
            assert db.get(AgentTask, f"group-task-running-{case_id}").status == "suspended"

        create_group = await client.post(
            f"/api/cases/{case_id}/bot-groups",
            json={
                "name": "新地点群",
                "member_slugs": ["evidence", "research"],
                "initial_message": "请直接给出法规结论",
            },
        )
        assert create_group.status_code == 409
        assert "法规复核尚未完成" in create_group.json()["detail"]

        group_message = await client.post(
            f"/api/cases/{case_id}/bot-groups/group-{case_id}/messages",
            json={"body": "请按新地点回答劳动法规问题"},
        )
        assert group_message.status_code == 409
        with Session(get_engine()) as db:
            assert db.exec(
                select(Message).where(Message.case_id == case_id, Message.channel == f"group:group-{case_id}")
            ).all() == []

        # An ordinary chat starts the full legal wave; a named Bot cannot bypass it.
        ordinary_chat = await client.post(
            f"/api/cases/{case_id}/messages/stream",
            json={"body": "广东劳动法下我的工资争议该怎么办？"},
        )
        assert ordinary_chat.status_code == 200, ordinary_chat.text
        named_bot_chat = await client.post(
            f"/api/cases/{case_id}/messages/stream",
            json={"body": "@research 请按新地点重新检索法规"},
        )
        assert named_bot_chat.status_code == 200, named_bot_chat.text
        with Session(get_engine()) as db:
            tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
            assert any(task.task_kind == "legal_research" for task in tasks)
            assert not any(task.task_kind == "user_reply" for task in tasks)
            assert len([task for task in tasks if task.task_kind == "fact_sorting"]) == 1
            case = db.get(Case, case_id)
            assert case is not None and case.region_reanalysis_required is True


async def test_resume_starts_region_reanalysis_even_when_region_change_cleared_halted(tmp_path, monkeypatch):
    monkeypatch.setattr("app.event_engine.EventEngine.enqueue_task", lambda _self, _task_id: None)
    async with running_app(tmp_path / "region-resume.db") as client:
        case_id = await _create_case_with_region_recheck(client)
        detail = await client.get(f"/api/cases/{case_id}")
        assert detail.json()["halted"] is False

        resumed = await client.post(f"/api/cases/{case_id}/resume")
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["region_reanalysis_required"] is True
        with Session(get_engine()) as db:
            tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
            assert {task.task_kind for task in tasks} >= {
                "fact_sorting",
                "legal_research",
                "review",
            }


async def test_upload_reports_blocked_and_explicitly_deferred_region_rechecks(tmp_path, monkeypatch):
    monkeypatch.setattr("app.event_engine.EventEngine.enqueue_task", lambda _self, _task_id: None)
    async with running_app(tmp_path / "region-upload-gates.db") as client:
        case_id = await _create_case_with_region_recheck(client)
        with Session(get_engine()) as db:
            db.add(
                AgentTask(
                    id=f"active-region-task-{case_id}",
                    case_id=case_id,
                    agent_id="research",
                    task_kind="legal_research",
                    status="queued",
                )
            )
            db.commit()

        blocked = await client.post(
            f"/api/cases/{case_id}/evidence/text",
            json={"filename": "补充说明.md", "text": "新地点的工作时间与工资情况。", "auto_start": True},
        )
        assert blocked.status_code == 200, blocked.text
        blocked_result = blocked.json()
        assert blocked_result["started"] is False
        assert blocked_result["region_reanalysis_required"] is True
        assert blocked_result["region_reanalysis_status"] == "waiting_for_active_tasks"
        assert "等待活动任务结束" in blocked_result["next_action"]

        deferred = await client.post(
            f"/api/cases/{case_id}/evidence/batch?defer_intake=true",
            files=[("files", ("补件.txt", "新的工资材料".encode("utf-8"), "text/plain"))],
        )
        assert deferred.status_code == 200, deferred.text
        deferred_result = deferred.json()
        assert deferred_result["workflow_queued"] is False
        assert deferred_result["region_reanalysis_required"] is True
        assert deferred_result["region_reanalysis_status"] == "not_started"
        assert "重新启动团队分析" in deferred_result["next_action"]

        with Session(get_engine()) as db:
            user_messages = db.exec(
                select(Message).where(Message.case_id == case_id, Message.sender == "efango")
            ).all()
            assert any("活动任务" in message.body for message in user_messages)
            assert any("自动启动已关闭" in message.body for message in user_messages)


async def test_region_gate_clears_only_after_current_evidence_is_reviewed(tmp_path):
    async with running_app(tmp_path / "region-gate-finish.db") as client:
        created = await client.post("/api/cases", json={"title": "重检完成标志", "summary": ""})
        case_id = created.json()["id"]
        root_at = "2026-01-01T00:00:00+08:00"
        gate_id = f"gate-{case_id}"
        with Session(get_engine()) as db:
            case = db.get(Case, case_id)
            assert case is not None
            case.status = "analyzing"
            case.region_reanalysis_required = True
            db.add(case)
            root = AgentTask(
                id=f"fact-{case_id}",
                case_id=case_id,
                agent_id="evidence",
                task_kind="fact_sorting",
                status="done",
                created_at=root_at,
            )
            analysis = AgentTask(
                id=f"analysis-{case_id}",
                case_id=case_id,
                agent_id="evidence",
                task_kind="evidence_analysis",
                status="done",
                depends_on=[root.id],
            )
            research = AgentTask(
                id=f"research-{case_id}",
                case_id=case_id,
                agent_id="research",
                task_kind="legal_research",
                status="done",
                depends_on=[root.id],
            )
            adversarial = AgentTask(
                id=f"adversarial-{case_id}",
                case_id=case_id,
                agent_id="adversarial",
                task_kind="adversarial",
                status="done",
                depends_on=[analysis.id, research.id],
            )
            review = AgentTask(
                id=f"review-{case_id}",
                case_id=case_id,
                agent_id="review",
                task_kind="review",
                status="done",
                depends_on=[adversarial.id],
            )
            gate = AgentTask(
                id=gate_id,
                case_id=case_id,
                agent_id="efango",
                task_kind="efango_gate",
                status="running",
                depends_on=[review.id],
            )
            db.add_all([root, analysis, research, adversarial, review, gate])
            db.add(
                Evidence(
                    id=f"early-evidence-{case_id}",
                    case_id=case_id,
                    filename="原材料.txt",
                    raw_text="重检开始前已上传",
                    created_at="2025-12-31T23:00:00+08:00",
                )
            )
            db.commit()

            _finish_region_reanalysis(db, case, gate)
            db.commit()
            db.refresh(case)
            assert case.region_reanalysis_required is False
            actions = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
            assert len([task for task in actions if task.task_kind == "fact_sorting"]) == 1

    async with running_app(tmp_path / "region-gate-late-evidence.db") as client:
        created = await client.post("/api/cases", json={"title": "重检中新增材料", "summary": ""})
        case_id = created.json()["id"]
        gate_id = f"gate-late-{case_id}"
        with Session(get_engine()) as db:
            case = db.get(Case, case_id)
            assert case is not None
            case.status = "analyzing"
            case.region_reanalysis_required = True
            db.add(case)
            root = AgentTask(
                id=f"fact-late-{case_id}",
                case_id=case_id,
                agent_id="evidence",
                task_kind="fact_sorting",
                status="done",
                created_at=root_at,
            )
            analysis = AgentTask(
                id=f"analysis-late-{case_id}",
                case_id=case_id,
                agent_id="evidence",
                task_kind="evidence_analysis",
                status="done",
                depends_on=[root.id],
            )
            research = AgentTask(
                id=f"research-late-{case_id}",
                case_id=case_id,
                agent_id="research",
                task_kind="legal_research",
                status="done",
                depends_on=[root.id],
            )
            adversarial = AgentTask(
                id=f"adversarial-late-{case_id}",
                case_id=case_id,
                agent_id="adversarial",
                task_kind="adversarial",
                status="done",
                depends_on=[analysis.id, research.id],
            )
            review = AgentTask(
                id=f"review-late-{case_id}",
                case_id=case_id,
                agent_id="review",
                task_kind="review",
                status="done",
                depends_on=[adversarial.id],
            )
            gate = AgentTask(
                id=gate_id,
                case_id=case_id,
                agent_id="efango",
                task_kind="efango_gate",
                status="running",
                depends_on=[review.id],
            )
            db.add_all([root, analysis, research, adversarial, review, gate])
            db.add(
                Evidence(
                    id=f"late-evidence-{case_id}",
                    case_id=case_id,
                    filename="新材料.txt",
                    raw_text="在法规重检启动后上传",
                    created_at=now_iso(),
                )
            )
            db.commit()

            followup_id = _finish_region_reanalysis(db, case, gate)
            assert followup_id
            db.refresh(case)
            assert case.region_reanalysis_required is True
            followup = db.get(AgentTask, followup_id)
            assert followup is not None
            assert followup.task_kind == "fact_sorting"
            assert followup.status == "waiting_dep"
            assert followup.depends_on == [gate_id]
