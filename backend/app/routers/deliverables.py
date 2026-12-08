import hashlib
import json
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlmodel import select

from app.audit import write_audit
from app.clock import now_iso
from app.db import session as open_session
from app.models import Case, LawyerReviewHistory
from app.models_artifacts import ArtifactVersion
from app.services.delivery import DISCLAIMER, build_evidence_schedule
from app.services.docx_export import markdown_to_docx_bytes

router = APIRouter(prefix="/api/cases", tags=["deliverables"])

_READY_STATUSES = {"approved", "archived"}


class LawyerReviewWrite(BaseModel):
    reviewer_name: str = Field(min_length=1, max_length=120)
    license_number: str | None = Field(default=None, max_length=80)
    outcome: Literal["approved", "changes_required"]
    notes: str | None = Field(default=None, max_length=4000)


def _document_hash(db, case: Case) -> str | None:
    rows = db.exec(select(ArtifactVersion).where(
        ArtifactVersion.case_id == case.id, ArtifactVersion.document_kind.not_in({"plan", "application", "evidence_schedule"})
    ).order_by(ArtifactVersion.version.desc())).all()
    current: dict[str, str] = {}
    for row in rows:
        current.setdefault(row.document_kind, row.content_hash)
    if case.plan_markdown and case.application_markdown:
        documents = [case.plan_markdown, case.application_markdown]
        if current:
            documents.append(current)
    elif current:
        documents = [current]
    else:
        return None
    serialized = json.dumps(documents, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _legacy_review_row(case: Case) -> LawyerReviewHistory | None:
    if (
        case.lawyer_review_status not in {"approved", "changes_required"}
        or not case.lawyer_review_reviewer_name
        or not case.lawyer_reviewed_at
        or not case.lawyer_review_document_hash
    ):
        return None
    return LawyerReviewHistory(
        id=f"legacy-{case.id}-{case.lawyer_reviewed_at}",
        case_id=case.id,
        reviewer_name=case.lawyer_review_reviewer_name,
        license_number=case.lawyer_review_license_number,
        outcome=case.lawyer_review_outcome or case.lawyer_review_status,
        notes=case.lawyer_review_notes,
        document_hash=case.lawyer_review_document_hash,
        identity_verified=False,
        reviewed_at=case.lawyer_reviewed_at,
    )


def _ensure_legacy_review(db, case: Case) -> None:
    """Preserve the pre-history single review row when an existing case is first read."""
    legacy = _legacy_review_row(case)
    if legacy is None:
        return
    existing = db.exec(
        select(LawyerReviewHistory).where(
            LawyerReviewHistory.case_id == case.id,
            LawyerReviewHistory.document_hash == legacy.document_hash,
            LawyerReviewHistory.reviewed_at == legacy.reviewed_at,
        )
    ).first()
    if existing is None:
        db.add(legacy)
        db.commit()


def _lawyer_review_payload(db, case: Case) -> dict:
    current_hash = _document_hash(db, case)
    _ensure_legacy_review(db, case)
    rows = db.exec(
        select(LawyerReviewHistory)
        .where(LawyerReviewHistory.case_id == case.id)
        .order_by(LawyerReviewHistory.reviewed_at.desc(), LawyerReviewHistory.id.desc())
        .limit(100)
    ).all()
    current_row = None
    if current_hash is not None:
        current_row = db.exec(
            select(LawyerReviewHistory)
            .where(
                LawyerReviewHistory.case_id == case.id,
                LawyerReviewHistory.document_hash == current_hash,
            )
            .order_by(LawyerReviewHistory.reviewed_at.desc(), LawyerReviewHistory.id.desc())
        ).first()
    current = current_row or None
    history = [
        {
            "id": row.id,
            "reviewer_name": row.reviewer_name,
            "license_number": row.license_number,
            "outcome": row.outcome,
            "notes": row.notes,
            "reviewed_at": row.reviewed_at,
            "document_hash": row.document_hash,
            "identity_verified": False,
            "is_current_document": current_hash is not None and row.document_hash == current_hash,
        }
        for row in rows
    ]
    return {
        "status": current.outcome if current is not None else "not_reviewed",
        "reviewer_name": current.reviewer_name if current is not None else None,
        "license_number": current.license_number if current is not None else None,
        "outcome": current.outcome if current is not None else None,
        "notes": current.notes if current is not None else None,
        "reviewed_at": current.reviewed_at if current is not None else None,
        "document_hash": current_hash,
        "identity_verified": False,
        "history": history,
    }


@router.get("/{case_id}/lawyer-review")
def get_lawyer_review(case_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        return _lawyer_review_payload(db, case)


@router.post("/{case_id}/lawyer-review")
def record_lawyer_review(case_id: str, body: LawyerReviewWrite) -> dict:
    reviewer_name = body.reviewer_name.strip()
    license_number = (body.license_number or "").strip() or None
    notes = (body.notes or "").strip() or None
    if not reviewer_name:
        raise HTTPException(status_code=422, detail="请填写复核人姓名")

    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        document_hash = _document_hash(db, case)
        if document_hash is None or case.region_reanalysis_required or (
            case.plan_markdown and case.application_markdown and case.status not in _READY_STATUSES
        ):
            raise HTTPException(status_code=409, detail="需先保存当前文书草稿并处理地点重检")
        stamp = now_iso()
        _ensure_legacy_review(db, case)
        db.add(
            LawyerReviewHistory(
                id=str(uuid4()),
                case_id=case_id,
                reviewer_name=reviewer_name,
                license_number=license_number,
                outcome=body.outcome,
                notes=notes,
                document_hash=document_hash,
                identity_verified=False,
                reviewed_at=stamp,
            )
        )
        case.lawyer_review_status = body.outcome
        case.lawyer_review_reviewer_name = reviewer_name
        case.lawyer_review_license_number = license_number
        case.lawyer_review_outcome = body.outcome
        case.lawyer_review_notes = notes
        case.lawyer_reviewed_at = stamp
        case.lawyer_review_document_hash = document_hash
        db.add(case)
        write_audit(
            db,
            case_id=case_id,
            actor="user",
            action="lawyer_review_recorded",
            payload={
                "outcome": body.outcome,
                "document_hash": document_hash,
                "license_number_provided": bool(license_number),
                "notes_provided": bool(notes),
                "identity_verified": False,
            },
            commit=False,
        )
        db.commit()
        db.refresh(case)
        return _lawyer_review_payload(db, case)


def _ensure_ready(case: Case | None) -> Case:
    if case is None:
        raise HTTPException(status_code=404, detail="案件不存在")
    if (
        case.status not in _READY_STATUSES
        or not case.plan_markdown
        or not case.application_markdown
        or case.region_reanalysis_required
    ):
        raise HTTPException(status_code=409, detail="AI 独立审查尚未通过或案件地点变更后仍需重新分析，不能提供文书草稿")
    return case


@router.get("/{case_id}/deliverables")
def get_deliverables(case_id: str) -> dict:
    with open_session() as db:
        case = _ensure_ready(db.get(Case, case_id))
        evidence_schedule = build_evidence_schedule(db, case_id)
        return {
            "plan_markdown": case.plan_markdown,
            "application_markdown": case.application_markdown,
            "evidence_schedule_markdown": evidence_schedule,
            "disclaimer": DISCLAIMER,
        }


@router.get("/{case_id}/deliverables/export")
def export_deliverables(
    case_id: str,
    doc: str = Query(default="all"),
    format: str = Query(default="docx"),
) -> Response:
    if doc not in {"plan", "application", "evidence_schedule", "all"}:
        raise HTTPException(status_code=400, detail="未知导出文书类型")
    if format not in {"docx", "md"}:
        raise HTTPException(status_code=400, detail="仅支持 docx 或 md 导出格式")
    with open_session() as db:
        case = _ensure_ready(db.get(Case, case_id))
        schedule_md = build_evidence_schedule(db, case_id)
        if doc == "plan":
            title = f"{case.title}-维权行动方案"
            markdown_text = case.plan_markdown
        elif doc == "application":
            title = f"{case.title}-劳动仲裁申请书"
            markdown_text = case.application_markdown
        elif doc == "evidence_schedule":
            title = f"{case.title}-证据目录与质证提纲"
            markdown_text = schedule_md
        else:
            title = f"{case.title}-全套劳动维权文书"
            markdown_text = (
                f"{case.plan_markdown.strip()}\n\n---\n\n"
                f"{case.application_markdown.strip()}\n\n---\n\n"
                f"{schedule_md.strip()}\n"
            )

    safe_name = title.replace("/", "_").replace("\\", "_").replace('"', "")
    if format == "md":
        filename = f"{safe_name}.md"
        encoded = quote(filename)
        return Response(
            content=markdown_text.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )

    docx_bytes = markdown_to_docx_bytes(title, markdown_text, disclaimer=DISCLAIMER)
    filename = f"{safe_name}.docx"
    encoded = quote(filename)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
    )
