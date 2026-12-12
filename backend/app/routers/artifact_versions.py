"""Case-scoped immutable version history for ready legal draft documents."""

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from app.db import session as open_session
from app.models import Case
from app.services.artifact_versions import (
    MAX_ARTIFACT_CHARS,
    ArtifactServiceError,
    commit_snapshot,
    get_version as load_version,
    history_payload,
    save_manual_version,
)

router = APIRouter(prefix="/api/cases", tags=["artifact-versions"])


class ArtifactEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_version_id: str | None = Field(default=None, min_length=1, max_length=80)
    # Allow one character above the service limit so the route can return a
    # deliberate 413 response rather than silently truncating the document.
    content: str = Field(min_length=1, max_length=MAX_ARTIFACT_CHARS + 1)


def _raise_http(exc: ArtifactServiceError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/{case_id}/artifacts/{document_kind}/versions")
def get_artifact_versions(
    case_id: str,
    document_kind: str,
    diff_from: int | None = Query(default=None, ge=1),
) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        try:
            result = history_payload(db, case, document_kind, diff_from=diff_from)
            # The first read materializes a real baseline snapshot from the
            # already-ready Case document. No placeholder content is created.
            commit_snapshot(db)
            return result
        except ArtifactServiceError as exc:
            db.rollback()
            _raise_http(exc)


@router.get("/{case_id}/artifacts/{document_kind}/versions/{version_number}")
def get_artifact_version(
    case_id: str,
    document_kind: str,
    version_number: int = Path(ge=1),
) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        try:
            return load_version(db, case, document_kind, version_number)
        except ArtifactServiceError as exc:
            _raise_http(exc)


@router.post("/{case_id}/artifacts/{document_kind}/versions")
def create_artifact_version(case_id: str, document_kind: str, body: ArtifactEditRequest) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        try:
            return save_manual_version(
                db,
                case,
                document_kind,
                base_version_id=body.base_version_id,
                content=body.content,
            )
        except ArtifactServiceError as exc:
            db.rollback()
            _raise_http(exc)



_EXPORT_TITLES = {
    "civil_complaint": "民事起诉状",
    "administrative_claim": "行政起诉状",
    "rights_action_plan": "个人权益办理方案",
    "administrative_reconsideration": "行政复议申请书",
    "contract_negotiation": "合同谈判方案",
    "compliance_review": "合规审查",
    "corporate_resolution": "公司决议草稿",
    "ip_strategy": "知识产权保护方案",
    "defense_statement": "答辩状",
    "evidence_cross_exam": "质证意见",
    "criminal_defense_outline": "刑事辩护提纲",
    "enforcement_application": "强制执行申请书",
    "clause_review": "合同审查",
    "matter_checklist": "事项清单",
    "infringement_checklist": "侵权比对清单",
    "property_preservation": "财产保全申请书",
    "lawyer_investigation_order": "律师调查令申请书",
    "evidence_preservation": "证据保全申请书",
    "jurisdiction_objection": "管辖权异议申请书",
    "disclosure_extension": "延期举证申请书",
    "appeal_points": "上诉要点",
}


@router.get("/{case_id}/artifacts/{document_kind}/export")
def export_artifact(case_id: str, document_kind: str, format: str = Query(default="docx")):
    from urllib.parse import quote

    from fastapi.responses import Response

    from app.services.docx_export import markdown_to_docx_bytes
    from app.services.validation import DISCLAIMER

    if format not in {"md", "docx"}:
        raise HTTPException(400, "仅支持 md 和 docx")
    with open_session() as db:
        case = db.get(Case, case_id)
        try:
            history = history_payload(db, case, document_kind)
            commit_snapshot(db)
        except ArtifactServiceError as exc:
            db.rollback()
            _raise_http(exc)
        title = _EXPORT_TITLES.get(document_kind, document_kind) + "（草稿）"
        content = history["current"]["content"]
    name = quote(title.replace("/", "_").replace("\\", "_") + "." + format)
    if format == "md":
        data = content.encode("utf-8")
        media = "text/markdown; charset=utf-8"
    else:
        data = markdown_to_docx_bytes(title, content, disclaimer=DISCLAIMER)
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return Response(data, media_type=media, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
