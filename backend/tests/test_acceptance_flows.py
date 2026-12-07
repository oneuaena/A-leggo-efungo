"""Acceptance counterexamples: paraphrase can proceed; a self-note or a bare ack cannot."""

import json

import pytest
from sqlmodel import select

from app.db import session as open_session
from app.models import AgentTask, Evidence
from tests.harness import open_demo, running_app, wait_status

pytestmark = pytest.mark.asyncio

ATTENDANCE = """# 门店考勤机导出
人员：林晓晨
2026-03-02 签到 09:02 签退 21:10
2026-06-18 签到 09:00 签退 21:12
2026-10-19 签到 09:04 签退 21:15
2026-11-20 签到 09:03 签退 18:40
"""

MANAGER = """# 店长工作群记录
2026-03-03 周宁（店长）：林晓晨，这周开店、收货和晚班卫生都由你负责，听我安排。
2026-09-02 周宁：10月的班表我发群里了，缺勤要提前跟我请假。
"""

JUNE_WAGE = """# 公司对公账户回单
2026-07-20 公司对公账户向林晓晨转账 6800 元，用途：2026年6月工资。
"""

PARTY_NOTE = """# 当事人本人说明（未签字、无公章、无第三方来源）
转账日期：2026-07-20；对应月份：2026-06；金额：6800元；备注：补发工资
2026-03-02 上班打卡 09:00
主管说按我排班。
"""

DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核"


async def _upload(client, case_id: str, filename: str, text: str) -> None:
    response = await client.post(
        f"/api/cases/{case_id}/evidence",
        files={"file": (filename, text.encode("utf-8"), "text/markdown")},
    )
    assert response.status_code == 200, response.text


async def _submit_open_actions(client, case_id: str, note: str) -> None:
    detail = (await client.get(f"/api/cases/{case_id}")).json()
    open_items = [item for item in detail["actions"] if item["status"] == "open"]
    assert open_items
    for item in open_items:
        response = await client.post(
            f"/api/cases/{case_id}/actions/{item['id']}/submit",
            json={"note": note},
        )
        assert response.status_code == 200, response.text


def _latest_output(case_id: str, task_kind: str) -> dict:
    with open_session() as db:
        rows = db.exec(
            select(AgentTask).where(
                AgentTask.case_id == case_id,
                AgentTask.task_kind == task_kind,
                AgentTask.status == "done",
            )
        ).all()
        assert rows
        return json.loads(max(rows, key=lambda row: row.created_at).output_ref)


async def test_paraphrased_third_party_records_can_be_approved(tmp_path):
    async with running_app(tmp_path / "paraphrase.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        await _upload(client, case_id, "考勤机导出.md", ATTENDANCE)
        await _upload(client, case_id, "店长工作群.md", MANAGER)
        await _upload(client, case_id, "六月工资回单.md", JUNE_WAGE)
        stored = (await client.get(f"/api/cases/{case_id}")).json()
        combined = "\n".join(item["filename"] for item in stored["evidence"])
        with open_session() as db:
            raw = "\n".join(
                row.raw_text or ""
                for row in db.exec(select(Evidence).where(Evidence.case_id == case_id)).all()
            )
        assert "考勤机导出.md" in combined
        assert "人员：林晓晨" in raw
        assert "签到 09:02" in raw
        assert "听我安排" in raw
        assert "用途：2026年6月工资" in raw
        await _submit_open_actions(client, case_id, "第三方案材料已上传")
        detail = await wait_status(client, case_id, "approved")
        gaps = _latest_output(case_id, "evidence_analysis")["gaps"]
        assert not any(gap.get("severity") == "blocking" for gap in gaps)
        review = _latest_output(case_id, "review")
        assert review["passed"] is True
        assert review["model_decided"] is True
        delivered = await client.get(f"/api/cases/{case_id}/deliverables")
        assert delivered.status_code == 200
        body = delivered.json()
        for document in (body["plan_markdown"], body["application_markdown"]):
            assert document.startswith(DISCLAIMER)
            assert document.rstrip().endswith(DISCLAIMER)
            assert "第五十条" in document or "第三十条" in document
            assert "第二十七条" in document
        assert detail["deliverables_ready"] is True


async def test_party_note_does_not_close_gaps_or_emit_drafts(tmp_path):
    async with running_app(tmp_path / "self-note.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        await _upload(client, case_id, "当事人本人说明.md", PARTY_NOTE)
        with open_session() as db:
            raw = "\n".join(
                row.raw_text or ""
                for row in db.exec(select(Evidence).where(Evidence.case_id == case_id)).all()
            )
        assert "转账日期：2026-07-20；对应月份：2026-06；金额：6800元；备注：补发工资" in raw
        assert "2026-03-02 上班打卡 09:00" in raw
        assert "主管说按我排班。" in raw
        await _submit_open_actions(client, case_id, "已补")
        detail = await wait_status(client, case_id, "waiting_user")
        gaps = _latest_output(case_id, "evidence_analysis")["gaps"]
        blocking = {gap["code"] for gap in gaps if gap.get("severity") == "blocking"}
        assert {"no_attendance", "no_management", "missing_pay_record"} <= blocking
        review = _latest_output(case_id, "review")
        assert review["passed"] is False
        assert detail["status"] != "approved"
        assert detail["deliverables_ready"] is False
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


async def test_ack_without_a_new_file_does_not_emit_drafts(tmp_path):
    async with running_app(tmp_path / "ack-only.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        before = (await client.get(f"/api/cases/{case_id}")).json()
        assert not any("考勤" in item["filename"] for item in before["evidence"])
        await _submit_open_actions(client, case_id, "已补")
        detail = await wait_status(client, case_id, "waiting_user")
        review = _latest_output(case_id, "review")
        assert review["passed"] is False
        assert detail["status"] != "approved"
        assert detail["deliverables_ready"] is False
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


IMPERSONATION_NAMES = (
    "Efango",
    "efango",
    "EFANGO",
    " Efango ",
    "Ｅｆａｎｇｏ",
    "Efango-2",
    "Efango助理",
    "证据专员",
    "证据 专员",
    "审查专员（副）",
    "ReviewAgent",
    "Review Agent",
    "review-agent",
    "Evidence",
    "review_",
)


async def test_builtin_impersonation_is_rejected_after_normalization(tmp_path):
    async with running_app(tmp_path / "impersonate.db") as client:
        created = await client.post("/api/cases", json={"title": "冒名", "summary": ""})
        case_id = created.json()["id"]
        for name in IMPERSONATION_NAMES:
            response = await client.post(
                f"/api/cases/{case_id}/bots",
                json={
                    "name": name,
                    "role": "试图占用内置席位",
                    "mandate": "这个名字不该被创建。",
                    "tool_allowlist": ["list_facts"],
                },
            )
            assert response.status_code == 409, name
        allowed = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "材料核对员",
                "role": "只核对已有材料",
                "mandate": "不冒用内置席位。",
                "tool_allowlist": ["list_facts"],
            },
        )
        assert allowed.status_code == 200, allowed.text
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        spawned = [bot for bot in bots if bot["origin"] == "spawned"]
        assert [bot["display_name"] for bot in spawned] == ["材料核对员"]
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        rejected = [item for item in audit if item["action"] == "spawn_rejected" and item["payload"].get("reason") == "impersonation"]
        assert len(rejected) >= len(IMPERSONATION_NAMES)
