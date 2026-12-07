from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app.db import session as open_session
from app.models import Case
from app.services.delivery import DISCLAIMER, build_evidence_schedule
from app.services.docx_export import markdown_to_docx_bytes

router = APIRouter(prefix="/api/cases", tags=["deliverables"])

_READY_STATUSES = {"approved", "archived"}


def _ensure_ready(case: Case | None) -> Case:
    if case is None:
        raise HTTPException(status_code=404, detail="案件不存在")
    if (
        case.status not in _READY_STATUSES
        or not case.plan_markdown
        or not case.application_markdown
    ):
        raise HTTPException(status_code=409, detail="AI 独立审查尚未通过，不能提供文书草稿")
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
