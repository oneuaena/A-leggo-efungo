"""Routine history records actual manual, scheduled, failed, and recovered runs."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.clock import now
from app.db import get_engine
from app.models import BotRoutine
from app.models_routine_runs import BotRoutineRun
from app.services import bot_features
from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def _create_case_and_routine(client, title: str, kind: str = "dossier_health_check") -> tuple[str, str]:
    case_response = await client.post("/api/cases", json={"title": title, "summary": ""})
    assert case_response.status_code == 200, case_response.text
    case_id = case_response.json()["id"]
    routine_response = await client.post(
        f"/api/cases/{case_id}/bot-routines",
        json={"kind": kind, "interval_minutes": 60},
    )
    assert routine_response.status_code == 200, routine_response.text
    return case_id, routine_response.json()["routine"]["id"]


async def test_manual_runs_persist_results_errors_and_case_scoped_pages(tmp_path, monkeypatch):
    async with running_app(tmp_path / "routine-history.db") as client:
        case_id, routine_id = await _create_case_and_routine(client, "巡检历史")
        other_case_id, _ = await _create_case_and_routine(client, "另一案卷")

        monkeypatch.setattr(bot_features, "_routine_message", lambda *_args: "本次发现一项待核对事项。")
        first = await client.post(f"/api/cases/{case_id}/bot-routines/{routine_id}/run-now")
        assert first.status_code == 200, first.text
        assert first.json()["routine"]["last_status"] == "notified"

        monkeypatch.setattr(bot_features, "_routine_message", lambda *_args: None)
        second = await client.post(f"/api/cases/{case_id}/bot-routines/{routine_id}/run-now")
        assert second.status_code == 200, second.text

        monkeypatch.setattr(
            bot_features,
            "_routine_message",
            lambda *_args: (_ for _ in ()).throw(RuntimeError("connector error api_key=sk-12345678901234567890")),
        )
        failed = await client.post(f"/api/cases/{case_id}/bot-routines/{routine_id}/run-now")
        assert failed.status_code == 200, failed.text
        assert failed.json()["routine"]["last_status"] == "error"

        page = await client.get(
            f"/api/cases/{case_id}/bot-routine-runs?routine_id={routine_id}&limit=2&offset=0"
        )
        assert page.status_code == 200, page.text
        data = page.json()
        assert data["total"] == 3
        assert len(data["runs"]) == 2
        assert data["runs"][0]["status"] == "failed"
        assert "api_key" not in data["runs"][0]["error_summary"]
        assert "12345678901234567890" not in data["runs"][0]["error_summary"]
        assert data["runs"][0]["finished_at"]
        assert data["runs"][1]["outcome"] == "clear"
        assert data["runs"][1]["output_summary"] == "本次检查未发现需要提醒的新事项。"

        next_page = await client.get(
            f"/api/cases/{case_id}/bot-routine-runs?routine_id={routine_id}&limit=2&offset=2"
        )
        assert next_page.status_code == 200
        assert len(next_page.json()["runs"]) == 1
        assert next_page.json()["runs"][0]["outcome"] == "notified"
        assert next_page.json()["runs"][0]["output_summary"] == "本次发现一项待核对事项。"

        cross_case = await client.get(
            f"/api/cases/{other_case_id}/bot-routine-runs?routine_id={routine_id}"
        )
        assert cross_case.status_code == 200
        assert cross_case.json()["total"] == 0
        all_runs = await client.get(f"/api/cases/{case_id}/bot-routine-runs")
        assert all_runs.json()["total"] == 3


async def test_scheduled_run_is_recorded_with_trigger_and_result(tmp_path, monkeypatch):
    async with running_app(tmp_path / "routine-scheduled.db") as client:
        case_id, routine_id = await _create_case_and_routine(client, "定时巡检")
        monkeypatch.setattr(bot_features, "_routine_message", lambda *_args: "定时发现新事项。")
        with Session(get_engine()) as db:
            routine = db.get(BotRoutine, routine_id)
            assert routine is not None
            routine.next_run_at = (now() - timedelta(minutes=1)).isoformat(timespec="microseconds")
            db.add(routine)
            db.commit()

        assert bot_features.run_due_routines() == 1
        history = await client.get(f"/api/cases/{case_id}/bot-routine-runs?routine_id={routine_id}")
        assert history.status_code == 200
        run = history.json()["runs"][0]
        assert run["trigger_type"] == "scheduled"
        assert run["status"] == "succeeded"
        assert run["outcome"] == "notified"
        assert run["output_summary"] == "定时发现新事项。"


async def test_stale_run_is_closed_as_timeout_before_recovery_execution(tmp_path, monkeypatch):
    async with running_app(tmp_path / "routine-recovery.db") as client:
        case_id, routine_id = await _create_case_and_routine(client, "重启恢复")
        started = now() - timedelta(minutes=20)
        started_iso = started.isoformat(timespec="microseconds")
        with Session(get_engine()) as db:
            routine = db.get(BotRoutine, routine_id)
            assert routine is not None
            routine.running_since = started_iso
            routine.run_claim_token = "interrupted-execution"
            routine.next_run_at = (now() + timedelta(days=1)).isoformat(timespec="microseconds")
            db.add(routine)
            db.add(
                BotRoutineRun(
                    execution_id="interrupted-execution",
                    case_id=case_id,
                    routine_id=routine_id,
                    routine_kind=routine.kind,
                    routine_title=None,
                    trigger_type="scheduled",
                    status="running",
                    started_at=started_iso,
                )
            )
            db.commit()
        monkeypatch.setattr(bot_features, "_routine_message", lambda *_args: None)

        assert bot_features.run_due_routines() == 1
        with Session(get_engine()) as db:
            previous = db.get(BotRoutineRun, "interrupted-execution")
            assert previous is not None
            assert previous.status == "timeout"
            assert previous.finished_at
            latest = db.exec(
                select(BotRoutineRun)
                .where(BotRoutineRun.case_id == case_id, BotRoutineRun.execution_id != "interrupted-execution")
            ).one()
            assert latest.trigger_type == "recovery"
            assert latest.status == "succeeded"
            assert latest.outcome == "clear"


async def test_custom_timeout_and_idempotent_finalization(tmp_path, monkeypatch):
    async with running_app(tmp_path / "routine-timeout.db") as client:
        case_response = await client.post("/api/cases", json={"title": "自定义超时", "summary": ""})
        assert case_response.status_code == 200, case_response.text
        case_id = case_response.json()["id"]
        created = await client.post(
            f"/api/cases/{case_id}/bot-routines/custom",
            json={"title": "只读检查", "prompt": "检查本案最近变化", "interval_minutes": 60},
        )
        assert created.status_code == 200, created.text
        routine_id = created.json()["routine"]["id"]

        async def timeout(*_args):
            raise TimeoutError("routine deadline")

        monkeypatch.setattr(bot_features, "_generate_custom_routine_output", timeout)
        response = await client.post(f"/api/cases/{case_id}/bot-routines/{routine_id}/run-now")
        assert response.status_code == 200, response.text
        history = await client.get(f"/api/cases/{case_id}/bot-routine-runs?routine_id={routine_id}")
        run = history.json()["runs"][0]
        assert run["status"] == "timeout"
        assert run["finished_at"]

        with Session(get_engine()) as db:
            execution = db.get(BotRoutineRun, run["execution_id"])
            assert execution is not None
            before = execution.finished_at
            assert bot_features._set_routine_run_result(
                db,
                run["execution_id"],
                status="failed",
                finished_at="2099-01-01T00:00:00+08:00",
                error_summary="should not overwrite",
            ) is False
            db.commit()
            db.refresh(execution)
            assert execution.status == "timeout"
            assert execution.finished_at == before


async def test_deleting_active_routine_keeps_cancelled_history(tmp_path):
    async with running_app(tmp_path / "routine-delete.db") as client:
        case_id, routine_id = await _create_case_and_routine(client, "取消历史")
        execution_id = "delete-in-flight-execution"
        started = now().isoformat(timespec="microseconds")
        with Session(get_engine()) as db:
            routine = db.get(BotRoutine, routine_id)
            assert routine is not None
            routine.running_since = started
            routine.run_claim_token = execution_id
            db.add(routine)
            db.add(
                BotRoutineRun(
                    execution_id=execution_id,
                    case_id=case_id,
                    routine_id=routine_id,
                    routine_kind=routine.kind,
                    routine_title=None,
                    trigger_type="manual",
                    status="running",
                    started_at=started,
                )
            )
            db.commit()

        deleted = await client.delete(f"/api/cases/{case_id}/bot-routines/{routine_id}")
        assert deleted.status_code == 200, deleted.text
        history = await client.get(f"/api/cases/{case_id}/bot-routine-runs")
        assert history.status_code == 200
        run = history.json()["runs"][0]
        assert run["execution_id"] == execution_id
        assert run["status"] == "cancelled"
        assert run["finished_at"]
        assert "删除" in run["error_summary"]
