"""Human-reviewed, per-case Bot continuity notes."""

from __future__ import annotations

import hashlib
from functools import wraps
from threading import RLock
from uuid import uuid4

from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.models import AgentDefinition, AgentMemory, AgentTask
from app.services.roster import resolve_definition

MAX_MEMORY_CANDIDATES_PER_BOT = 10
MAX_APPROVED_MEMORIES_PER_BOT = 12
MAX_PROMPT_MEMORY_ENTRIES = 5
MAX_PROMPT_MEMORY_CHARS = 5000
_memory_lock = RLock()


def _serialize_memory_proposal(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _memory_lock:
            return function(*args, **kwargs)

    return wrapped


def memory_payload(row: AgentMemory, display_name: str | None = None) -> dict:
    return {
        "id": row.id,
        "scope": row.scope,
        "case_id": row.case_id,
        "agent_slug": row.agent_slug,
        "agent_name": display_name or row.agent_slug,
        "content": row.content,
        "content_hash": row.content_hash,
        "status": row.status,
        "version": row.version,
        "source_task_id": row.source_task_id,
        "source_task_kind": row.source_task_kind,
        "created_at": row.created_at,
        "reviewed_at": row.reviewed_at,
        "reviewed_by": row.reviewed_by,
    }


@_serialize_memory_proposal
def propose_agent_memory(
    session: Session,
    *,
    case_id: str,
    agent_slug: str,
    task_id: str,
    content: str,
) -> dict:
    clean = (content or "").strip()
    if not clean:
        return {"ok": False, "reason": "记忆内容不能为空"}
    if len(clean) > 1200:
        return {"ok": False, "reason": "单条记忆不能超过 1200 个字符"}
    task = session.get(AgentTask, task_id)
    definition = resolve_definition(session, case_id, agent_slug)
    if (
        task is None
        or task.case_id != case_id
        or task.agent_id != agent_slug
        or task.status != "running"
        or definition is None
    ):
        return {"ok": False, "reason": "只能由本案当前运行中的 Bot 任务提出记忆"}
    session.refresh(definition)
    if definition.status != "active":
        return {"ok": False, "reason": "已停用的 Bot 不能提出记忆"}
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()
    existing = session.exec(
        select(AgentMemory).where(
            AgentMemory.case_id == case_id,
            AgentMemory.agent_slug == agent_slug,
            AgentMemory.content_hash == digest,
            AgentMemory.status.in_(["candidate", "approved"]),
        )
    ).first()
    if existing is not None:
        return {"ok": True, "duplicate": True, "memory": memory_payload(existing, definition.display_name)}
    rows = session.exec(
        select(AgentMemory).where(
            AgentMemory.case_id == case_id,
            AgentMemory.agent_slug == agent_slug,
        )
    ).all()
    pending = [row for row in rows if row.status == "candidate"]
    if len(pending) >= MAX_MEMORY_CANDIDATES_PER_BOT:
        return {"ok": False, "reason": f"每个 Bot 最多保留 {MAX_MEMORY_CANDIDATES_PER_BOT} 条待审核记忆"}
    row = AgentMemory(
        id=str(uuid4()),
        case_id=case_id,
        agent_slug=agent_slug,
        content=clean,
        content_hash=digest,
        status="candidate",
        version=max((item.version for item in rows), default=0) + 1,
        source_task_id=task.id,
        source_task_kind=task.task_kind,
        created_at=now_iso(),
    )
    session.add(row)
    write_audit(
        session,
        case_id=case_id,
        actor=agent_slug,
        action="agent_memory_proposed",
        payload={
            "memory_id": row.id,
            "task_id": task.id,
            "content_hash": digest,
            "content_chars": len(clean),
            "version": row.version,
        },
        commit=False,
    )
    session.commit()
    session.refresh(row)
    return {"ok": True, "duplicate": False, "memory": memory_payload(row, definition.display_name)}


def list_agent_memories(session: Session, case_id: str) -> list[dict]:
    rows = session.exec(
        select(AgentMemory)
        .where(AgentMemory.case_id == case_id)
        .order_by(AgentMemory.created_at.desc(), AgentMemory.id.desc())
    ).all()
    definitions = session.exec(select(AgentDefinition)).all()
    names = {row.slug: row.display_name for row in definitions if row.origin == "builtin"}
    names.update(
        {
            row.slug: row.display_name
            for row in definitions
            if row.origin == "spawned" and row.case_id == case_id
        }
    )
    return [memory_payload(row, names.get(row.agent_slug)) for row in rows]


def review_agent_memory(
    session: Session,
    *,
    case_id: str,
    memory_id: str,
    decision: str,
    reviewer: str = "user",
) -> dict:
    row = session.get(AgentMemory, memory_id)
    if row is None or row.case_id != case_id:
        return {"ok": False, "reason": "找不到本案的 Bot 记忆"}
    if row.status != "candidate":
        return {"ok": False, "reason": "只有待审核记忆可以审核"}
    if decision not in {"approve", "reject"}:
        return {"ok": False, "reason": "审核决定无效"}
    if decision == "approve":
        source_task = session.get(AgentTask, row.source_task_id) if row.source_task_id else None
        if source_task is None or source_task.case_id != case_id or source_task.status != "done":
            return {"ok": False, "reason": "来源任务尚未成功完成，暂时不能启用这条记忆"}
        approved = session.exec(
            select(AgentMemory).where(
                AgentMemory.case_id == case_id,
                AgentMemory.agent_slug == row.agent_slug,
                AgentMemory.status == "approved",
            )
        ).all()
        if len(approved) >= MAX_APPROVED_MEMORIES_PER_BOT:
            return {
                "ok": False,
                "reason": f"每个 Bot 最多启用 {MAX_APPROVED_MEMORIES_PER_BOT} 条记忆，请先归档旧记忆",
            }
        row.status = "approved"
    else:
        row.status = "rejected"
    row.reviewed_at = now_iso()
    row.reviewed_by = reviewer
    session.add(row)
    write_audit(
        session,
        case_id=case_id,
        actor=reviewer,
        action="agent_memory_reviewed",
        payload={"memory_id": row.id, "decision": decision, "content_hash": row.content_hash},
        commit=False,
    )
    session.commit()
    session.refresh(row)
    definition = resolve_definition(session, case_id, row.agent_slug)
    return {"ok": True, "memory": memory_payload(row, definition.display_name if definition else None)}


def archive_agent_memory(
    session: Session,
    *,
    case_id: str,
    memory_id: str,
    actor: str = "user",
) -> dict:
    row = session.get(AgentMemory, memory_id)
    if row is None or row.case_id != case_id:
        return {"ok": False, "reason": "找不到本案的 Bot 记忆"}
    if row.status != "approved":
        return {"ok": False, "reason": "只有已启用的记忆可以归档"}
    row.status = "archived"
    row.reviewed_at = now_iso()
    row.reviewed_by = actor
    session.add(row)
    write_audit(
        session,
        case_id=case_id,
        actor=actor,
        action="agent_memory_archived",
        payload={"memory_id": row.id, "content_hash": row.content_hash},
        commit=False,
    )
    session.commit()
    session.refresh(row)
    definition = resolve_definition(session, case_id, row.agent_slug)
    return {"ok": True, "memory": memory_payload(row, definition.display_name if definition else None)}


def approved_agent_memory(session: Session, case_id: str, agent_slug: str) -> list[dict]:
    rows = session.exec(
        select(AgentMemory)
        .where(
            AgentMemory.case_id == case_id,
            AgentMemory.agent_slug == agent_slug,
            AgentMemory.status == "approved",
        )
        .order_by(AgentMemory.created_at.desc(), AgentMemory.id.desc())
        .limit(MAX_PROMPT_MEMORY_ENTRIES)
    ).all()
    result: list[dict] = []
    total_chars = 0
    for row in rows:
        remaining = MAX_PROMPT_MEMORY_CHARS - total_chars
        if remaining <= 0:
            break
        content = (row.content or "")[:remaining]
        if not content:
            continue
        result.append(
            {
                "version": row.version,
                "source_task_id": row.source_task_id,
                "source_task_kind": row.source_task_kind,
                "content": content,
            }
        )
        total_chars += len(content)
    return result


def writing_preferences(session: Session, *, approved_only: bool = False) -> list[dict]:
    query = select(AgentMemory).where(AgentMemory.scope == "user_profile").order_by(AgentMemory.version.desc())
    if approved_only:
        query = query.where(AgentMemory.status == "approved").limit(1)
    else:
        query = query.limit(20)
    return [memory_payload(row, "写作偏好") for row in session.exec(query).all()]


@_serialize_memory_proposal
def propose_writing_preferences(session: Session, *, style: str, format_style: str) -> dict:
    styles = {"concise": "语句简洁", "formal": "正式书面措辞", "plain": "使用通俗表达"}
    formats = {"bullets": "优先使用分点", "prose": "优先使用自然段", "tables": "适合时使用表格"}
    text = f"{styles[style]}。{formats[format_style]}。"
    existing = session.exec(select(AgentMemory).where(AgentMemory.scope == "user_profile")
                            .order_by(AgentMemory.version.desc()).limit(1)).first()
    if existing and existing.content == text and existing.status in {"candidate", "approved"}:
        return memory_payload(existing, "写作偏好")
    row = AgentMemory(
        id=str(uuid4()), case_id="", agent_slug="writing_preferences", scope="user_profile",
        content=text, content_hash=hashlib.sha256(text.encode()).hexdigest(),
        version=(existing.version + 1) if existing else 1,
    )
    session.add(row)
    write_audit(session, case_id=None, actor="user", action="writing_preferences_proposed",
                payload={"memory_id": row.id}, commit=False)
    session.commit()
    return memory_payload(row, "写作偏好")


@_serialize_memory_proposal
def review_writing_preferences(session: Session, memory_id: str, approve: bool) -> dict:
    row = session.get(AgentMemory, memory_id)
    if row is None or row.scope != "user_profile" or row.status != "candidate":
        raise ValueError("找不到待审核的写作偏好")
    if approve:
        for prior in session.exec(select(AgentMemory).where(
            AgentMemory.scope == "user_profile", AgentMemory.status == "approved"
        )):
            prior.status = "archived"
            session.add(prior)
    row.status = "approved" if approve else "rejected"
    row.reviewed_by = "user"
    row.reviewed_at = now_iso()
    session.add(row)
    write_audit(session, case_id=None, actor="user", action="writing_preferences_reviewed",
                payload={"memory_id": row.id, "status": row.status}, commit=False)
    session.commit()
    return memory_payload(row, "写作偏好")
