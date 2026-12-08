"""A new waiting_user wave and a user upload each get their own notices."""

import asyncio
import os

import pytest
from sqlmodel import select

from app.db import session as open_session
from app.models import DomainEvent
from app.message_bus import notify_user
from tests.harness import open_demo, running_app, wait_status
from tests.test_acceptance_flows import PARTY_NOTE, _submit_open_actions, _upload

pytestmark = pytest.mark.asyncio


async def _messages(client, case_id: str) -> list[dict]:
    response = await client.get(f"/api/cases/{case_id}/messages")
    response.raise_for_status()
    return response.json()["messages"]


async def _until(client, case_id: str, predicate, timeout: float = 8):
    last: list[dict] = []
    for _ in range(int(timeout * 10)):
        last = await _messages(client, case_id)
        if predicate(last):
            return last
        await asyncio.sleep(0.1)
    raise AssertionError([item.get("dedupe_key") for item in last])


async def test_second_waiting_wave_notifies_again(tmp_path):
    async with running_app(tmp_path / "second-wait.db") as client:
        os.environ["WAITING_REMINDER_SECONDS"] = "0"
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        first = await _until(
            client,
            case_id,
            lambda rows: len({item["dedupe_key"] for item in rows if (item.get("dedupe_key") or "").startswith(f"waiting-reminder:{case_id}:")}) >= 1,
        )
        first_actions = [
            item["id"]
            for item in (await client.get(f"/api/cases/{case_id}")).json()["actions"]
            if item["status"] == "open"
        ]
        assert first_actions
        for action_id in first_actions:
            assert any(item.get("dedupe_key") == f"action:{case_id}:{action_id}" for item in first)
        assert any((item.get("dedupe_key") or "").startswith(f"waiting-summary:{case_id}:") for item in first)
        await _upload(client, case_id, "当事人本人说明.md", PARTY_NOTE)
        await _submit_open_actions(client, case_id, "已补")
        await wait_status(client, case_id, "waiting_user")
        second = await _until(
            client,
            case_id,
            lambda rows: len({item["dedupe_key"] for item in rows if (item.get("dedupe_key") or "").startswith(f"waiting-reminder:{case_id}:")}) >= 2
            and len({item["dedupe_key"] for item in rows if (item.get("dedupe_key") or "").startswith(f"waiting-summary:{case_id}:")}) >= 2,
        )
        open_actions = [
            item["id"]
            for item in (await client.get(f"/api/cases/{case_id}")).json()["actions"]
            if item["status"] == "open"
        ]
        assert open_actions
        assert set(open_actions).isdisjoint(first_actions)
        for action_id in open_actions:
            assert any(item.get("dedupe_key") == f"action:{case_id}:{action_id}" for item in second)
        summaries = {item["dedupe_key"] for item in second if (item.get("dedupe_key") or "").startswith(f"waiting-summary:{case_id}:")}
        reminders = {item["dedupe_key"] for item in second if (item.get("dedupe_key") or "").startswith(f"waiting-reminder:{case_id}:")}
        assert len(summaries) >= 2
        assert len(reminders) >= 2


async def test_user_upload_sends_a_fresh_resume_notice(tmp_path):
    async with running_app(tmp_path / "user-upload.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        await _submit_open_actions(client, case_id, "已补")
        await wait_status(client, case_id, "waiting_user")
        await _upload(client, case_id, "当事人补充说明.md", "这是当事人另行上传的说明，不是演示补充包。\n")
        await _submit_open_actions(client, case_id, "已上传")
        messages = await _messages(client, case_id)
        resumes = [
            item
            for item in messages
            if (item.get("dedupe_key") or "").startswith(f"resume:{case_id}:")
        ]
        assert len({item["dedupe_key"] for item in resumes}) >= 2
        assert all(item["proactive"] is True for item in resumes)


async def test_other_case_events_do_not_open_a_gap(tmp_path):
    async with running_app(tmp_path / "sse-iso.db") as client:
        case_a = (await client.post("/api/cases", json={"title": "甲", "summary": ""})).json()["id"]
        case_b = (await client.post("/api/cases", json={"title": "乙", "summary": ""})).json()["id"]
        with open_session() as db:
            notify_user(db, case_a, "甲案件第一条", dedupe_key=f"a1:{case_a}")
            notify_user(db, case_b, "乙案件插入", dedupe_key=f"b1:{case_b}")
            notify_user(db, case_b, "乙案件再插入", dedupe_key=f"b2:{case_b}")
            notify_user(db, case_a, "甲案件第二条", dedupe_key=f"a2:{case_a}")
            rows = db.exec(select(DomainEvent).where(DomainEvent.case_id == case_a).order_by(DomainEvent.id)).all()
        anchor = next(row.id for row in rows if "甲案件第一条" in (row.payload_json or ""))
        replay = await client.get(f"/api/cases/{case_a}/stream?once=1&last_event_id={anchor}")
        assert replay.status_code == 200
        assert '"event_type": "gap"' not in replay.text
        assert "甲案件第二条" in replay.text
        assert "乙案件" not in replay.text
