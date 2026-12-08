"""Case-scoped immutable legal document versions and atomic manual edits."""

import hashlib
import json

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlmodel import select

from app.db import init_db, reset_engine, session as open_session
from app.models import AgentTask, AuditLog, Case, LawyerReviewHistory
from app.models_artifacts import ArtifactVersion
from app.routers.artifact_versions import router
from app.services.validation import DISCLAIMER

pytestmark = pytest.mark.asyncio

PLAN = f"""{DISCLAIMER}

# 维权行动方案

## 事实与待核验事项
先核对原始材料。

{DISCLAIMER}
"""

APPLICATION = f"""{DISCLAIMER}

# 劳动仲裁申请书（草稿）

## 申请人
姓名：[待核验]
性别：[待核验]
年龄：[待核验]
职业：[待核验]
工作单位：[待核验]
通讯地址：[待核验]
联系电话：[待核验]
住所：[待核验]

## 被申请人
名称：[待核验]
住所：[待核验]
法定代表人：[待核验]
职务：[待核验]

## 仲裁请求
1. [待核验]

## 事实与理由
[待核验]

## 证据和证据来源
[待核验]
证人姓名和住所：无

{DISCLAIMER}
"""


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'artifacts.db'}")
    monkeypatch.setenv("LLM_API_KEY", "")
    reset_engine()
    # Importing the router registers ArtifactVersion with SQLModel metadata.
    init_db()
    app = FastAPI()
    app.include_router(router)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as test_client:
        yield test_client
    reset_engine()


def _new_case(case_id: str, *, status: str = "approved") -> Case:
    return Case(
        id=case_id,
        title=f"案卷 {case_id}",
        status=status,
        lifecycle_stage="方案与执行",
        plan_markdown=PLAN if status in {"approved", "archived"} else None,
        application_markdown=APPLICATION if status in {"approved", "archived"} else None,
    )


def _insert_case(case: Case, *, task_id: str | None = None, reviewed: bool = False) -> None:
    with open_session() as db:
        if reviewed:
            review_hash = hashlib.sha256(
                json.dumps(
                    [case.plan_markdown, case.application_markdown],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            case.lawyer_review_status = "approved"
            case.lawyer_review_reviewer_name = "测试复核人"
            case.lawyer_review_license_number = "未验证"
            case.lawyer_review_outcome = "approved"
            case.lawyer_review_notes = "已复核原版本"
            case.lawyer_reviewed_at = "2026-12-01T12:00:00+08:00"
            case.lawyer_review_document_hash = review_hash
            db.add(
                LawyerReviewHistory(
                    id=f"review-{case.id}",
                    case_id=case.id,
                    reviewer_name="测试复核人",
                    license_number="未验证",
                    outcome="approved",
                    notes="已复核原版本",
                    document_hash=review_hash,
                    identity_verified=False,
                    reviewed_at="2026-12-01T12:00:00+08:00",
                )
            )
        db.add(case)
        if task_id:
            db.add(
                AgentTask(
                    id=task_id,
                    case_id=case.id,
                    agent_id="efango",
                    status="done",
                    task_kind="efango_gate",
                    output_ref=json.dumps(
                        {"plan_markdown": PLAN, "application_markdown": APPLICATION},
                        ensure_ascii=False,
                    ),
                )
            )
        db.commit()


def _versions(case_id: str, kind: str = "plan") -> list[ArtifactVersion]:
    with open_session() as db:
        return db.exec(
            select(ArtifactVersion)
            .where(
                ArtifactVersion.case_id == case_id,
                ArtifactVersion.document_kind == kind,
            )
            .order_by(ArtifactVersion.version)
        ).all()


async def test_history_materializes_real_source_and_edit_returns_diff_and_audit(client):
    _insert_case(_new_case("case-a"), task_id="gate-a", reviewed=True)

    response = await client.get("/api/cases/case-a/artifacts/plan/versions")
    assert response.status_code == 200, response.text
    initial = response.json()
    assert set(initial) == {"case_id", "document_kind", "current_version", "current", "history", "diff"}
    assert initial["current_version"] == 1
    assert initial["current"]["content"] == PLAN
    assert initial["current"]["source"] == "efango_gate"
    assert initial["current"]["source_task_id"] == "gate-a"
    assert initial["current"]["author"] == "efango"
    assert initial["current"]["author_verified"] is False
    assert initial["current"]["created_at"]
    assert initial["current"]["content_hash"] == hashlib.sha256(PLAN.encode("utf-8")).hexdigest()
    assert initial["diff"] is None

    edited = PLAN.replace("先核对原始材料。", "先逐项核对原始材料并保留来源。")
    saved = await client.post(
        "/api/cases/case-a/artifacts/plan/versions",
        json={"base_version_id": initial["current"]["id"], "content": edited},
    )
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert result["current_version"] == 2
    assert result["current"]["content"] == edited
    assert result["current"]["source"] == "user_edit"
    assert result["current"]["source_task_id"] == "gate-a"
    assert result["current"]["parent_version"] == 1
    assert result["current"]["author"] == "user"
    assert result["current"]["author_verified"] is False
    assert result["current"]["created_at"]
    assert result["current"]["content_hash"] == hashlib.sha256(edited.encode("utf-8")).hexdigest()
    assert result["diff"]["from_version"] == 1
    assert result["diff"]["to_version"] == 2
    assert "逐项核对原始材料并保留来源" in result["diff"]["unified_diff"]
    assert [item["version"] for item in result["history"]] == [2, 1]

    with open_session() as db:
        case = db.get(Case, "case-a")
        assert case is not None
        assert case.plan_markdown == edited
        assert case.lawyer_review_status == "not_reviewed"
        assert case.lawyer_review_reviewer_name is None
        assert case.lawyer_review_license_number is None
        assert case.lawyer_review_outcome is None
        assert case.lawyer_reviewed_at is None
        assert case.lawyer_review_document_hash is None
        old_review = db.get(LawyerReviewHistory, "review-case-a")
        assert old_review is not None
        current_review_hash = hashlib.sha256(
            json.dumps(
                [case.plan_markdown, case.application_markdown],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        assert old_review.document_hash != current_review_hash
        audit_rows = db.exec(
            select(AuditLog).where(AuditLog.case_id == "case-a").order_by(AuditLog.created_at)
        ).all()
        version_audits = [row for row in audit_rows if row.action == "artifact_version_created"]
        assert len(version_audits) == 2
        edit_audit = json.loads(version_audits[-1].payload_json)
        assert edit_audit["document_kind"] == "plan"
        assert edit_audit["version"] == 2
        assert edit_audit["source"] == "user_edit"
        assert edit_audit["author"] == "user"
        assert edit_audit["content_hash"] == result["current"]["content_hash"]
        assert edit_audit["content_chars"] == len(edited)
        assert "content" not in edit_audit
        assert any(row.action == "lawyer_review_invalidated_by_artifact_edit" for row in audit_rows)


async def test_case_readiness_is_required_before_baseline_version(client):
    _insert_case(_new_case("case-waiting", status="waiting_user"))

    response = await client.get("/api/cases/case-waiting/artifacts/plan/versions")
    assert response.status_code == 409
    assert _versions("case-waiting") == []


async def test_derived_evidence_schedule_has_read_only_snapshots(client):
    _insert_case(_new_case("case-a"))
    response = await client.get("/api/cases/case-a/artifacts/evidence_schedule/versions")
    assert response.status_code == 200, response.text
    baseline = response.json()
    assert baseline["current"]["source"] == "evidence_schedule_builder"
    assert baseline["current"]["author"] == "system"
    assert "证据目录与举证质证提纲" in baseline["current"]["content"]

    edit = await client.post(
        "/api/cases/case-a/artifacts/evidence_schedule/versions",
        json={
            "base_version_id": baseline["current"]["id"],
            "content": baseline["current"]["content"] + "\n用户编辑",
        },
    )
    assert edit.status_code == 409
    assert len(_versions("case-a", "evidence_schedule")) == 1


async def test_foreign_case_base_version_is_rejected(client):
    _insert_case(_new_case("case-a"))
    _insert_case(_new_case("case-b"))
    first = (await client.get("/api/cases/case-a/artifacts/plan/versions")).json()
    (await client.get("/api/cases/case-b/artifacts/plan/versions")).raise_for_status()

    response = await client.post(
        "/api/cases/case-b/artifacts/plan/versions",
        json={
            "base_version_id": first["current"]["id"],
            "content": PLAN.replace("先核对原始材料。", "跨案编辑内容。"),
        },
    )
    assert response.status_code == 404
    assert _versions("case-b")[0].content == PLAN


async def test_empty_and_oversized_documents_are_rejected_without_version(client):
    _insert_case(_new_case("case-a"))
    baseline = (await client.get("/api/cases/case-a/artifacts/plan/versions")).json()
    url = "/api/cases/case-a/artifacts/plan/versions"

    empty = await client.post(
        url,
        json={"base_version_id": baseline["current"]["id"], "content": "   "},
    )
    assert empty.status_code == 422

    oversized = await client.post(
        url,
        json={
            "base_version_id": baseline["current"]["id"],
            "content": "x" * (1_000_000 + 1),
        },
    )
    assert oversized.status_code == 413
    assert len(_versions("case-a")) == 1


async def test_failed_audit_rolls_back_case_edit_and_version_row(client, monkeypatch):
    _insert_case(_new_case("case-a"))
    baseline = (await client.get("/api/cases/case-a/artifacts/plan/versions")).json()

    def fail_audit(*args, **kwargs):
        del args, kwargs
        raise RuntimeError("simulated audit persistence failure")

    monkeypatch.setattr("app.services.artifact_versions.write_audit", fail_audit)
    response = await client.post(
        "/api/cases/case-a/artifacts/plan/versions",
        json={
            "base_version_id": baseline["current"]["id"],
            "content": PLAN.replace("先核对原始材料。", "该修改必须回滚。"),
        },
    )
    assert response.status_code == 500

    with open_session() as db:
        case = db.get(Case, "case-a")
        assert case is not None and case.plan_markdown == PLAN
        rows = db.exec(
            select(ArtifactVersion).where(
                ArtifactVersion.case_id == "case-a",
                ArtifactVersion.document_kind == "plan",
            )
        ).all()
        assert len(rows) == 1
        assert not db.exec(
            select(AuditLog).where(
                AuditLog.case_id == "case-a",
                AuditLog.action == "lawyer_review_invalidated_by_artifact_edit",
            )
        ).first()

