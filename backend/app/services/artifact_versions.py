"""Version history for generated case documents.

Versions are append-only. A manual edit writes a new version, updates the
matching Case field, clears the current lawyer-review declaration, and writes
its audit row in one database transaction.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from uuid import uuid4

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.models import AgentTask, Case
from app.models_artifacts import ArtifactVersion
from app.practice_areas import area_for_case, documents_for_case
from app.services.validation import DRAFT_SECTIONS, DeliverableWrite, draft_completeness_error

DOCUMENT_FIELDS = {
    "plan": "plan_markdown",
    "application": "application_markdown",
}
READ_ONLY_DOCUMENT_KINDS = {"evidence_schedule"}
ALIASES = {"action_plan": "plan", "arbitration_application": "application"}
LEGACY_DOCUMENT_KINDS = set(DOCUMENT_FIELDS) | READ_ONLY_DOCUMENT_KINDS
READY_CASE_STATUSES = {"approved", "archived"}
MAX_ARTIFACT_CHARS = 1_000_000
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024


class ArtifactServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _check_ready(case: Case | None, document_kind: str) -> Case:
    if document_kind not in LEGACY_DOCUMENT_KINDS and document_kind not in DRAFT_SECTIONS:
        raise ArtifactServiceError(404, "不支持的文书类型")
    if case is None or case.status == "deleting":
        raise ArtifactServiceError(404, "案件不存在")
    if document_kind not in documents_for_case(case):
        raise ArtifactServiceError(404, "文书不适用于本案领域或立场")
    if document_kind not in LEGACY_DOCUMENT_KINDS:
        return case
    if (
        case.status not in READY_CASE_STATUSES
        or case.region_reanalysis_required
        or not case.plan_markdown
        or not case.application_markdown
    ):
        raise ArtifactServiceError(409, "AI 独立审查尚未通过或案件仍需重新分析，文书尚未就绪")
    if document_kind in DOCUMENT_FIELDS:
        content = getattr(case, DOCUMENT_FIELDS[document_kind], None)
        if not isinstance(content, str) or not content.strip():
            raise ArtifactServiceError(409, "该文书尚未就绪")
    return case


def _current_document_content(session: Session, case: Case, document_kind: str) -> str:
    if document_kind in DOCUMENT_FIELDS:
        content = getattr(case, DOCUMENT_FIELDS[document_kind], None)
    else:
        from app.services.delivery import build_evidence_schedule

        content = build_evidence_schedule(session, case.id)
    if not isinstance(content, str) or not content.strip():
        raise ArtifactServiceError(409, "该文书尚未就绪")
    return content


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _latest_version(session: Session, case_id: str, document_kind: str) -> ArtifactVersion | None:
    return session.exec(
        select(ArtifactVersion)
        .where(
            ArtifactVersion.case_id == case_id,
            ArtifactVersion.document_kind == document_kind,
        )
        .order_by(ArtifactVersion.version.desc())
        .limit(1)
    ).first()


def _matching_source_task(
    session: Session,
    case_id: str,
    document_kind: str,
    content: str,
) -> str | None:
    if document_kind not in DOCUMENT_FIELDS:
        return None
    field = DOCUMENT_FIELDS[document_kind]
    tasks = session.exec(
        select(AgentTask)
        .where(
            AgentTask.case_id == case_id,
            AgentTask.task_kind == "efango_gate",
            AgentTask.status == "done",
        )
        .order_by(AgentTask.updated_at.desc(), AgentTask.created_at.desc())
    ).all()
    for task in tasks:
        try:
            payload = json.loads(task.output_ref or "")
        except (json.JSONDecodeError, TypeError):
            continue
        task_content = payload.get(field)
        if isinstance(task_content, str) and task_content.strip() == content.strip():
            return task.id
    return None


def _write_version_audit(session: Session, row: ArtifactVersion) -> None:
    write_audit(
        session,
        case_id=row.case_id,
        actor=row.author,
        action="artifact_version_created",
        payload={
            "artifact_version_id": row.id,
            "document_kind": row.document_kind,
            "version": row.version,
            "source": row.source,
            "source_task_id": row.source_task_id,
            "parent_version": row.parent_version,
            "author": row.author,
            "author_verified": row.author_verified,
            "content_hash": row.content_hash,
            "content_chars": len(row.content),
        },
        commit=False,
    )


def _create_snapshot(
    session: Session,
    case: Case,
    document_kind: str,
    content: str,
    *,
    source: str,
    source_task_id: str | None,
    author: str,
) -> ArtifactVersion:
    previous = _latest_version(session, case.id, document_kind)
    row = ArtifactVersion(
        id=str(uuid4()),
        case_id=case.id,
        document_kind=document_kind,
        version=(previous.version + 1) if previous else 1,
        content=content,
        content_hash=_content_hash(content),
        source=source,
        source_task_id=source_task_id,
        parent_version=previous.version if previous else None,
        author=author,
        author_verified=False,
        created_at=now_iso(),
    )
    session.add(row)
    _write_version_audit(session, row)
    return row


def ensure_current_version(
    session: Session,
    case: Case,
    document_kind: str,
) -> ArtifactVersion:
    """Snapshot a ready Case field when no matching version exists yet.

    This also captures later pipeline regeneration without changing or
    overwriting any existing version. The source task is recorded only when
    its completed output exactly matches the saved Case document.
    """
    document_kind = ALIASES.get(document_kind, document_kind)
    _check_ready(case, document_kind)
    if document_kind in DRAFT_SECTIONS:
        row = _latest_version(session, case.id, document_kind)
        if row is None:
            raise ArtifactServiceError(404, "该文书尚无草稿")
        return row
    content = _current_document_content(session, case, document_kind)
    digest = _content_hash(content)
    latest = _latest_version(session, case.id, document_kind)
    if latest is not None and latest.content_hash == digest:
        return latest

    source_task_id = _matching_source_task(session, case.id, document_kind, content)
    if document_kind == "evidence_schedule":
        source, author = "evidence_schedule_builder", "system"
    else:
        source = "efango_gate" if source_task_id else "case_snapshot"
        author = "efango" if source_task_id else "system"
    return _create_snapshot(
        session,
        case,
        document_kind,
        content,
        source=source,
        source_task_id=source_task_id,
        author=author,
    )


def version_payload(row: ArtifactVersion, *, include_content: bool = False) -> dict:
    payload = {
        "id": row.id,
        "case_id": row.case_id,
        "document_kind": row.document_kind,
        "version": row.version,
        "content_hash": row.content_hash,
        "source": row.source,
        "source_task_id": row.source_task_id,
        "parent_version": row.parent_version,
        "author": row.author,
        "author_verified": bool(row.author_verified),
        "created_at": row.created_at,
        "content_chars": len(row.content),
    }
    if include_content:
        payload["content"] = row.content
    return payload


def _version_by_number(
    session: Session,
    case_id: str,
    document_kind: str,
    version: int,
) -> ArtifactVersion | None:
    return session.exec(
        select(ArtifactVersion).where(
            ArtifactVersion.case_id == case_id,
            ArtifactVersion.document_kind == document_kind,
            ArtifactVersion.version == version,
        )
    ).first()


def _version_by_id(
    session: Session,
    case_id: str,
    document_kind: str,
    version_id: str,
) -> ArtifactVersion | None:
    return session.exec(
        select(ArtifactVersion).where(
            ArtifactVersion.case_id == case_id,
            ArtifactVersion.document_kind == document_kind,
            ArtifactVersion.id == version_id,
        )
    ).first()


def _diff_payload(previous: ArtifactVersion, current: ArtifactVersion) -> dict:
    diff_lines = list(
        difflib.unified_diff(
            previous.content.splitlines(),
            current.content.splitlines(),
            fromfile=f"version-{previous.version}",
            tofile=f"version-{current.version}",
            lineterm="",
        )
    )
    return {
        "from_version": previous.version,
        "to_version": current.version,
        "unified_diff": "\n".join(diff_lines),
        "additions": sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++")),
        "deletions": sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---")),
    }


def history_payload(
    session: Session,
    case: Case,
    document_kind: str,
    *,
    diff_from: int | None = None,
) -> dict:
    document_kind = ALIASES.get(document_kind, document_kind)
    current = ensure_current_version(session, case, document_kind)
    rows = session.exec(
        select(ArtifactVersion)
        .where(
            ArtifactVersion.case_id == case.id,
            ArtifactVersion.document_kind == document_kind,
        )
        .order_by(ArtifactVersion.version.desc())
    ).all()
    diff = None
    if diff_from is not None:
        previous = _version_by_number(session, case.id, document_kind, diff_from)
        if previous is None:
            raise ArtifactServiceError(404, "找不到该文书版本")
        diff = _diff_payload(previous, current)
    return {
        "case_id": case.id,
        "document_kind": document_kind,
        "current_version": current.version,
        "current": version_payload(current, include_content=True),
        "history": [version_payload(row) for row in rows],
        "diff": diff,
    }


def get_version(
    session: Session,
    case: Case,
    document_kind: str,
    version_number: int,
) -> dict:
    document_kind = ALIASES.get(document_kind, document_kind)
    _check_ready(case, document_kind)
    row = _version_by_number(session, case.id, document_kind, version_number)
    if row is None:
        raise ArtifactServiceError(404, "找不到该文书版本")
    return {
        "case_id": case.id,
        "document_kind": document_kind,
        "version": version_payload(row, include_content=True),
    }


def _validate_manual_document(case: Case, document_kind: str, content: str) -> None:
    if document_kind in READ_ONLY_DOCUMENT_KINDS:
        raise ArtifactServiceError(409, "证据目录由案卷材料生成，需修改案卷内容后重新生成")
    plan = content if document_kind == "plan" else case.plan_markdown or ""
    application = content if document_kind == "application" else case.application_markdown or ""
    checked = DeliverableWrite.model_validate(
        {"plan_markdown": plan, "application_markdown": application}
    )
    if not checked.disclaimer_present():
        raise ArtifactServiceError(422, "行动方案和仲裁申请书都必须保留首尾免责声明")
    completeness_error = checked.application_completeness_error()
    if completeness_error:
        raise ArtifactServiceError(422, completeness_error)


def save_manual_version(
    session: Session,
    case: Case,
    document_kind: str,
    *,
    base_version_id: str | None,
    content: str,
    source: str = "user_edit",
    commit: bool = True,
) -> dict:
    """Append a validated version and invalidate review in the same transaction."""
    document_kind = ALIASES.get(document_kind, document_kind)
    _check_ready(case, document_kind)
    if document_kind in READ_ONLY_DOCUMENT_KINDS:
        raise ArtifactServiceError(409, "证据目录由案卷材料生成，当前为只读版本")
    if not content.strip():
        raise ArtifactServiceError(422, "文书正文不能为空")
    if len(content) > MAX_ARTIFACT_CHARS or len(content.encode("utf-8")) > MAX_ARTIFACT_BYTES:
        raise ArtifactServiceError(413, "文书正文超过大小限制")

    if document_kind in DRAFT_SECTIONS:
        error = draft_completeness_error(document_kind, content, area_for_case(case).slug)
        if error:
            raise ArtifactServiceError(422, error)
        current = _latest_version(session, case.id, document_kind)
    else:
        _validate_manual_document(case, document_kind, content)
        current = ensure_current_version(session, case, document_kind)

    if base_version_id is not None and _version_by_id(session, case.id, document_kind, base_version_id) is None:
        raise ArtifactServiceError(404, "找不到本案该文书的基础版本")
    if (current.id if current else None) != base_version_id:
        raise ArtifactServiceError(409, "文书已产生新版本，请刷新后再保存")
    if current and _content_hash(content) == current.content_hash:
        raise ArtifactServiceError(409, "正文没有变化，无需创建新版本")

    created = _create_snapshot(
        session, case, document_kind, content, source=source,
        source_task_id=current.source_task_id if current else None,
        author="user" if source == "user_edit" else "system",
    )
    if document_kind in DOCUMENT_FIELDS:
        setattr(case, DOCUMENT_FIELDS[document_kind], content)

    previous_review_hash = case.lawyer_review_document_hash
    case.lawyer_review_status = "not_reviewed"
    case.lawyer_review_reviewer_name = None
    case.lawyer_review_license_number = None
    case.lawyer_review_outcome = None
    case.lawyer_review_notes = None
    case.lawyer_reviewed_at = None
    case.lawyer_review_document_hash = None
    case.updated_at = now_iso()
    session.add(case)

    write_audit(
        session,
        case_id=case.id,
        actor="user",
        action="lawyer_review_invalidated_by_artifact_edit",
        payload={
            "document_kind": document_kind,
            "artifact_version_id": created.id,
            "previous_review_hash_present": bool(previous_review_hash),
            "new_content_hash": created.content_hash,
        },
        commit=False,
    )
    try:
        session.commit() if commit else session.flush()
    except (IntegrityError, OperationalError) as exc:
        session.rollback()
        raise ArtifactServiceError(409, "文书版本发生并发冲突，请刷新后再保存") from exc
    except Exception:
        session.rollback()
        raise
    session.refresh(case)
    session.refresh(created)
    return history_payload(session, case, document_kind, diff_from=current.version if current else None)


def commit_snapshot(session: Session) -> None:
    """Commit a lazy baseline or regenerated Case snapshot and its audit row."""
    try:
        session.commit()
    except (IntegrityError, OperationalError) as exc:
        session.rollback()
        raise ArtifactServiceError(409, "文书版本发生并发冲突，请刷新后重试") from exc
    except Exception:
        session.rollback()
        raise
