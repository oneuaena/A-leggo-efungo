import asyncio
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app.audit import write_audit
from app.clock import now_iso
from app.config import BACKEND_ROOT, PROJECT_ROOT
from app.db import session as open_session
from app.message_bus import notify_user
from app.models import ActionItem, Case, CaseParty, Evidence, LegalElement
from sqlmodel import select
from app.schemas import EvidenceRole, TextEvidenceCreate
from app.services.files import FileResourceLimitExceeded, ParseFailed, read_bytes
from app.services.intake import ensure_intake, schedule_case_followup
from app.services.litigation import queue_opponent_round

router = APIRouter(prefix="/api/cases", tags=["evidence"])

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_BATCH_FILES = 10
MAX_BATCH_BYTES = 40 * 1024 * 1024


def _continue_after_upload(db, case: Case, request: Request) -> bool:
    enqueue = request.app.state.engine.enqueue_task
    if case.region_reanalysis_required:
        return schedule_case_followup(db, case, enqueue)
    if case.status == "intake":
        ensure_intake(db, case.id, enqueue)
        return True
    elif case.status in {"waiting_user", "approved", "analyzing", "adversarial_review", "failed"}:
        return schedule_case_followup(db, case, enqueue)
    return False


def _queue_uploaded_material(db, case: Case, request: Request, ids: list[str], role: EvidenceRole) -> bool:
    if role == "own_material":
        return _continue_after_upload(db, case, request)
    tasks = [queue_opponent_round(db, case, db.get(Evidence, evidence_id)) for evidence_id in ids]
    for task in tasks:
        if task is not None:
            request.app.state.engine.enqueue_task(task.id)
    return any(task is not None for task in tasks)


def _region_reanalysis_upload_feedback(
    db,
    case: Case,
    *,
    evidence_ids: list[str],
    workflow_queued: bool,
    auto_start_requested: bool,
    readable: bool,
) -> dict:
    """Make an outstanding region gate visible after every upload outcome."""
    if not case.region_reanalysis_required:
        return {}

    if workflow_queued:
        status = "queued"
        message = "材料已保存，地点变更后的完整法规复核已排队。复核期间请查看案件进度。"
        next_action = "查看本案进度"
    elif not readable:
        status = "waiting_for_readable_material"
        message = (
            "材料已保存，但系统没有提取到可检索文字；地点变更后的法规复核仍未完成。"
            "请补充可检索文本或 OCR 结果，再在案卷页启动团队分析。"
        )
        next_action = "补充可检索文本或 OCR 结果，再启动团队分析"
    elif not auto_start_requested:
        status = "not_started"
        message = (
            "材料已保存，自动启动已关闭；地点变更后的法规复核仍待处理。"
            "材料全部补齐后，请在案卷页点击“重新启动团队分析”。"
        )
        next_action = "材料补齐后，重新启动团队分析"
    else:
        status = "waiting_for_active_tasks"
        message = (
            "材料已保存，但本案仍有活动任务，暂时无法排入新的地点复核。"
            "请等待活动任务结束；若案卷仍显示地点重检待办，请点击“重新启动团队分析”。"
        )
        next_action = "等待活动任务结束；若仍待重检，重新启动团队分析"

    evidence_key = ",".join(sorted(evidence_ids)) or "no-readable-evidence"
    notify_user(
        db,
        case.id,
        message,
        dedupe_key=f"region-reanalysis-upload:{case.id}:{evidence_key}:{status}",
    )
    return {
        "region_reanalysis_required": True,
        "region_reanalysis_status": status,
        "message": message,
        "next_action": next_action,
    }


def _parse_upload(filename: str, data: bytes) -> tuple[str, str | None]:
    try:
        return read_bytes(filename, data), None
    except FileResourceLimitExceeded as exc:
        raise HTTPException(status_code=413, detail=f"文件《{filename}》超过解压资源限制：{exc}") from exc
    except ParseFailed as exc:
        return "", str(exc)


def _ingest_bytes(
    db,
    *,
    case: Case,
    filename: str,
    mime: str,
    data: bytes,
    source_kind: str = "user_upload",
    document_role: EvidenceRole = "own_material",
    parsed_result: tuple[str, str | None] | None = None,
) -> dict:
    clean_name = Path(filename or "upload.txt").name or "upload.txt"
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"文件《{clean_name}》超过 20MB 限制")
    text, failed = parsed_result if parsed_result is not None else _parse_upload(clean_name, data)
    folder = BACKEND_ROOT / "data" / "uploads" / case.id
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"{uuid4().hex}-{clean_name}"
    destination.write_bytes(data)
    row = Evidence(
        id=str(uuid4()),
        case_id=case.id,
        filename=clean_name,
        mime=mime or "application/octet-stream",
        raw_text=text,
        source_kind=source_kind,
        document_role=document_role,
        storage_path=str(destination),
        created_at=now_iso(),
    )
    db.add(row)
    db.commit()
    if failed:
        write_audit(
            db,
            case_id=case.id,
            actor="evidence",
            action="evidence_parse_failed",
            payload={"filename": clean_name, "error": failed},
        )
        action = ActionItem(
            id=str(uuid4()),
            case_id=case.id,
            title="请提供可检索文本",
            detail=f"{clean_name} 无法抽出文字（{failed}）。请改传可复制的文本、Word、Excel 或 Markdown。",
            status="open",
            required_kind="text",
            action_kind=f"pdf_text:{clean_name}",
            created_at=now_iso(),
        )
        db.add(action)
        db.commit()
        notify_user(
            db,
            case.id,
            f"我没能读出《{clean_name}》里的文字。请上传可检索的文本、Word/Excel 或 Markdown，否则这份材料不能进入事实链。",
            action.id,
            dedupe_key=f"pdf-unreadable:{case.id}:{clean_name}",
        )
    else:
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="evidence_uploaded",
            payload={"filename": clean_name, "char_count": len(text), "source_kind": source_kind},
        )
    return {
        "id": row.id,
        "filename": clean_name,
        "parsed": not failed,
        "char_count": len(text),
        "error": failed,
        "document_role": document_role,
    }


@router.post("/{case_id}/evidence")
async def upload_evidence(
    case_id: str,
    request: Request,
    file: UploadFile = File(...),
    defer_intake: bool = False,
    document_role: EvidenceRole = "own_material",
) -> dict:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        clean_name = Path(file.filename or "upload.txt").name or "upload.txt"
        raise HTTPException(status_code=413, detail=f"文件《{clean_name}》超过 20MB 限制")
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        parsed = await asyncio.to_thread(_parse_upload, Path(file.filename or "upload.txt").name, data)
        db.refresh(case)
        if case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        result = _ingest_bytes(
            db,
            case=case,
            filename=file.filename or "upload.txt",
            mime=file.content_type or "application/octet-stream",
            data=data,
            source_kind="user_upload",
            document_role=document_role,
            parsed_result=parsed,
        )
        workflow_queued = False
        if result["parsed"] and not defer_intake:
            workflow_queued = _queue_uploaded_material(db, case, request, [result["id"]], document_role)
        result["workflow_queued"] = workflow_queued
        result.update(
            _region_reanalysis_upload_feedback(
                db,
                case,
                evidence_ids=[result["id"]],
                workflow_queued=workflow_queued,
                auto_start_requested=not defer_intake,
                readable=result["parsed"],
            )
        )
        return result


@router.post("/{case_id}/evidence/batch")
async def upload_evidence_batch(
    case_id: str,
    request: Request,
    files: list[UploadFile] = File(...),
    defer_intake: bool = False,
    document_role: EvidenceRole = "own_material",
) -> dict:
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一个文件")
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(status_code=413, detail="一次最多上传 10 个文件")

    payloads: list[tuple[str, str, bytes]] = []
    total_bytes = 0
    for item in files:
        remaining_bytes = MAX_BATCH_BYTES - total_bytes
        read_limit = min(MAX_UPLOAD_BYTES, remaining_bytes)
        data = await item.read(read_limit + 1)
        clean_name = Path(item.filename or "upload.txt").name or "upload.txt"
        if len(data) > read_limit:
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail=f"文件《{clean_name}》超过 20MB 限制")
            raise HTTPException(status_code=413, detail="本次批量上传总大小超过 40MB 限制")
        total_bytes += len(data)
        payloads.append(
            (
                item.filename or "upload.txt",
                item.content_type or "application/octet-stream",
                data,
            )
        )
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        results = []
        for fname, media_type, data in payloads:
            parsed = await asyncio.to_thread(_parse_upload, Path(fname).name, data)
            db.refresh(case)
            if case.status == "deleting":
                raise HTTPException(status_code=404, detail="案件不存在")
            results.append(_ingest_bytes(
                db,
                case=case,
                filename=fname,
                mime=media_type,
                data=data,
                source_kind="user_upload",
                document_role=document_role,
                parsed_result=parsed,
            ))
        any_parsed = any(item["parsed"] for item in results)
        workflow_queued = False
        if any_parsed and not defer_intake:
            workflow_queued = _queue_uploaded_material(
                db, case, request, [item["id"] for item in results if item["parsed"]], document_role,
            )
        result = {
            "items": results,
            "uploaded_count": len(results),
            "parsed_count": sum(1 for item in results if item["parsed"]),
            "failed_count": sum(1 for item in results if not item["parsed"]),
            "workflow_queued": workflow_queued,
        }
        result.update(
            _region_reanalysis_upload_feedback(
                db,
                case,
                evidence_ids=[item["id"] for item in results],
                workflow_queued=workflow_queued,
                auto_start_requested=not defer_intake,
                readable=any_parsed,
            )
        )
        return result


@router.post("/{case_id}/evidence/text")
def upload_text_evidence(case_id: str, body: TextEvidenceCreate, request: Request) -> dict:
    clean_text = body.text.strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="文本内容不能为空")
    if len(clean_text.encode("utf-8")) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文字材料不能超过 20MiB")
    raw_name = Path(body.filename).name or "补充说明.md"
    if "." not in raw_name:
        raw_name = f"{raw_name}.md"
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        folder = BACKEND_ROOT / "data" / "uploads" / case_id
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / f"{uuid4().hex}-{raw_name}"
        destination.write_text(clean_text, encoding="utf-8")
        row = Evidence(
            id=str(uuid4()),
            case_id=case_id,
            filename=raw_name,
            mime="text/markdown",
            raw_text=clean_text,
            source_kind="user_text",
            document_role=body.document_role,
            storage_path=str(destination),
            created_at=now_iso(),
        )
        db.add(row)
        db.commit()
        write_audit(
            db,
            case_id=case_id,
            actor="user",
            action="evidence_uploaded",
            payload={"filename": raw_name, "char_count": len(clean_text), "source_kind": "user_text"},
        )
        started = _queue_uploaded_material(db, case, request, [row.id], body.document_role) if body.auto_start else False
        result = {
            "id": row.id,
            "filename": raw_name,
            "parsed": True,
            "char_count": len(clean_text),
            "started": started,
        }
        result.update(
            _region_reanalysis_upload_feedback(
                db,
                case,
                evidence_ids=[row.id],
                workflow_queued=started,
                auto_start_requested=body.auto_start,
                readable=True,
            )
        )
        return result


@router.get("/{case_id}/evidence/{evidence_id}")
def get_evidence_detail(case_id: str, evidence_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        row = db.get(Evidence, evidence_id)
        if row is None or row.case_id != case_id:
            raise HTTPException(status_code=404, detail="证据不存在")
        raw = row.raw_text or ""
        return {
            "id": row.id,
            "case_id": row.case_id,
            "filename": row.filename,
            "mime": row.mime,
            "source_kind": row.source_kind,
            "document_role": row.document_role,
            "probative_review": row.probative_review or {},
            "created_at": row.created_at,
            "char_count": len(raw),
            "raw_text": raw,
        }


@router.get("/{case_id}/evidence/{evidence_id}/original")
def download_evidence_original(case_id: str, evidence_id: str) -> FileResponse:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        row = db.get(Evidence, evidence_id)
        if row is None or row.case_id != case_id:
            raise HTTPException(status_code=404, detail="证据不存在")
        if not row.storage_path:
            raise HTTPException(status_code=404, detail="这份聊天陈述没有上传原件")
        try:
            original = Path(row.storage_path).resolve(strict=True)
        except OSError as exc:
            raise HTTPException(status_code=404, detail="原件文件不存在") from exc
        allowed_roots = (
            (BACKEND_ROOT / "data" / "uploads").resolve(),
            (PROJECT_ROOT / "demo_data").resolve(),
        )
        if not original.is_file() or not any(root == original or root in original.parents for root in allowed_roots):
            raise HTTPException(status_code=404, detail="原件路径无效")
        return FileResponse(
            path=original,
            filename=Path(row.filename).name or "evidence",
            media_type=row.mime or "application/octet-stream",
        )


@router.delete("/{case_id}/evidence/{evidence_id}")
def delete_evidence(case_id: str, evidence_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        if case.status not in {"intake", "waiting_user"}:
            raise HTTPException(status_code=409, detail="当前阶段不可删除证据（仅初筛或待补充阶段支持移除）")
        row = db.get(Evidence, evidence_id)
        if row is None or row.case_id != case_id:
            raise HTTPException(status_code=404, detail="证据不存在")
        filename = row.filename
        storage_path = Path(row.storage_path)
        uploads_root = (BACKEND_ROOT / "data" / "uploads").resolve()
        try:
            resolved = storage_path.resolve()
            if uploads_root in resolved.parents and resolved.exists():
                resolved.unlink()
        except OSError:
            pass
        for model in (CaseParty, LegalElement):
            for linked in db.exec(select(model).where(model.case_id == case_id)):
                if evidence_id in (linked.evidence_ids or []):
                    linked.evidence_ids = [item for item in linked.evidence_ids if item != evidence_id]
                    if isinstance(linked, LegalElement) and not linked.evidence_ids and linked.coverage == "supported":
                        linked.coverage = "unverified"
                    db.add(linked)
        db.delete(row)
        db.commit()
        write_audit(
            db,
            case_id=case_id,
            actor="user",
            action="evidence_deleted",
            payload={"evidence_id": evidence_id, "filename": filename},
        )
        return {"deleted": True, "id": evidence_id, "filename": filename}
