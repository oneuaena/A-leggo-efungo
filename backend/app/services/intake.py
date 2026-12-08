"""Open a case wave and, after supplements, only the affected downstream tasks."""

from __future__ import annotations

from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.message_bus import notify_user
from app.models import AgentTask, Case, Evidence, Message
from app.services.tasks import add_task

SUPPLEMENT_TASK_MARKER = "supplement_wave:"


def is_supplement_root(task: AgentTask) -> bool:
    return task.task_kind == "fact_sorting" and (task.input_ref or "").startswith(SUPPLEMENT_TASK_MARKER)


def active_tasks(
    session: Session,
    case_id: str,
    *,
    include_user_replies: bool = True,
) -> list[AgentTask]:
    rows = session.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
    return [
        row
        for row in rows
        if row.status in {"queued", "running", "waiting_dep"}
        and (include_user_replies or not row.task_kind.endswith("user_reply"))
    ]


def capture_chat_claims(session: Session, case_id: str) -> Evidence | None:
    """Add bounded user chat statements to the dossier as unverified claims."""
    messages = session.exec(
        select(Message)
        .where(
            Message.case_id == case_id,
            Message.channel == "user",
            Message.sender == "user",
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(40)
    ).all()
    messages = list(reversed(messages))
    if not messages:
        return None

    header = (
        "# 聊天陈述（未经材料核验）\n\n"
        "以下是当事人在本案聊天中的原话。它们只可作为 user_claim（当事人主张），"
        "不能单独证明客观事实；提问、请求和寒暄不是事实。\n\n"
    )
    max_chars = 120_000
    selected: list[tuple[Message, str]] = []
    used = len(header)
    for message in reversed(messages):
        body = (message.body or "").strip()
        if not body:
            continue
        entry = f"## 用户原话 · {message.created_at} · 消息 {message.id}\n\n{body}\n\n"
        if used + len(entry) > max_chars:
            continue
        selected.append((message, entry))
        used += len(entry)
    selected.reverse()
    if not selected:
        return None

    omitted = len(messages) - len(selected)
    parts = [header]
    if omitted:
        parts.append(f"（为控制上下文大小，未附较早的 {omitted} 条聊天内容。）\n\n")
    parts.extend(entry for _, entry in selected)
    content = "".join(parts)
    evidence_id = f"chat-claims-{case_id}"
    row = session.get(Evidence, evidence_id)
    changed = row is None or row.raw_text != content
    if row is None:
        row = Evidence(
            id=evidence_id,
            case_id=case_id,
            filename="聊天陈述（当事人主张）.md",
            mime="text/markdown",
            raw_text=content,
            source_kind="user_chat_claim",
            storage_path="",
            created_at=now_iso(),
        )
    elif changed:
        row.filename = "聊天陈述（当事人主张）.md"
        row.mime = "text/markdown"
        row.raw_text = content
        row.source_kind = "user_chat_claim"
    if changed:
        session.add(row)
        write_audit(
            session,
            case_id=case_id,
            actor="user",
            action="chat_claims_captured",
            payload={"message_count": len(selected), "char_count": len(content)},
            commit=False,
        )
        session.commit()
    return row


def ensure_intake(session: Session, case_id: str, enqueue) -> AgentTask:
    capture_chat_claims(session, case_id)
    existing = session.exec(
        select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.task_kind == "efango_intake")
    ).first()
    if existing is not None:
        if existing.status in {"failed", "suspended"}:
            existing.status = "queued"
            existing.progress = 0
            existing.updated_at = now_iso()
            case = session.get(Case, case_id)
            if case is not None:
                case.halted = False
                case.updated_at = now_iso()
                session.add(case)
            session.add(existing)
            session.commit()
            enqueue(existing.id)
        return existing
    task = add_task(
        session,
        case_id=case_id,
        agent_id="efango",
        task_kind="efango_intake",
        status="queued",
    )
    enqueue(task.id)
    return task


def schedule_first_wave(
    session: Session,
    case_id: str,
    *,
    after_task_id: str | None = None,
    force: bool = False,
) -> str:
    existing = session.exec(
        select(AgentTask).where(
            AgentTask.case_id == case_id,
            AgentTask.task_kind == "fact_sorting",
        )
    ).all()
    if not force:
        for row in existing:
            if row.status in {"queued", "running", "waiting_dep", "done"}:
                return row.id
    fact = add_task(
        session,
        case_id=case_id,
        agent_id="evidence",
        task_kind="fact_sorting",
        depends_on=[after_task_id] if after_task_id else [],
        status="waiting_dep" if after_task_id else "queued",
        expected_output="写入三类事实节点，并给出各类数量。",
        context_task_ids=[],
    )
    analysis = add_task(
        session,
        case_id=case_id,
        agent_id="evidence",
        task_kind="evidence_analysis",
        depends_on=[fact.id],
        expected_output="给出阻塞性与提示性证据缺口，不引用对抗意见。",
        context_task_ids=[fact.id],
    )
    research = add_task(
        session,
        case_id=case_id,
        agent_id="research",
        task_kind="legal_research",
        depends_on=[fact.id],
        expected_output="只写入与知识库原文一致的法条引用编号。",
        context_task_ids=[fact.id],
    )
    adversarial = add_task(
        session,
        case_id=case_id,
        agent_id="adversarial",
        task_kind="adversarial",
        depends_on=[analysis.id, research.id],
        expected_output="列出仍成立的主要质疑，或指出哪些质疑已被补证回应。",
        context_task_ids=[analysis.id, research.id],
    )
    review = add_task(
        session,
        case_id=case_id,
        agent_id="review",
        task_kind="review",
        depends_on=[adversarial.id],
        expected_output="给出 passed、reasons 和 gaps。输入是事实、引用和质疑清单，不是聊天记录。",
        context_task_ids=[analysis.id, research.id, adversarial.id],
    )
    add_task(
        session,
        case_id=case_id,
        agent_id="efango",
        task_kind="efango_gate",
        depends_on=[review.id],
        expected_output="验收审查结论：通过则出具交付件，不通过则安排补件。",
        context_task_ids=[review.id],
    )
    return fact.id


def schedule_user_workflow(session: Session, case: Case, enqueue) -> str | None:
    """Start a fresh coordinated specialist wave for an explicit chat task."""
    capture_chat_claims(session, case.id)
    if any(task.task_kind != "group_reply" for task in active_tasks(session, case.id)):
        return None
    fact_id = schedule_first_wave(session, case.id, force=True)
    # Keep the gate closed for user and bot conversations until efango_gate
    # finishes the fresh evidence, research, and review wave. The worker clears
    # this flag only after that terminal task succeeds.
    case.status = "analyzing"
    case.lifecycle_stage = "研究与证据分析"
    case.halted = False
    case.updated_at = now_iso()
    session.add(case)
    session.commit()
    enqueue(fact_id)
    return fact_id


def schedule_case_followup(session: Session, case: Case, enqueue) -> bool:
    """Use a full law-and-evidence wave whenever the case location changed."""
    if case.region_reanalysis_required:
        return schedule_user_workflow(session, case, enqueue) is not None
    return schedule_supplement_wave(session, case, enqueue)


def schedule_supplement_wave(session: Session, case: Case, enqueue) -> bool:
    from sqlmodel import select

    from app.models import Evidence
    from app.services.tasks import enqueue_ready

    capture_chat_claims(session, case.id)
    evidence_rows = session.exec(select(Evidence).where(Evidence.case_id == case.id)).all()
    fresh = [row for row in evidence_rows if row.source_kind in {"supplement", "user_upload", "user_text"}]
    latest = max(
        (row for row in fresh if (row.raw_text or "").strip()),
        key=lambda row: row.created_at,
        default=None,
    )
    resume_token = latest.id if latest is not None else "none"

    # Coalesce uploads that arrive before an already queued supplement wave starts.
    rows = session.exec(select(AgentTask).where(AgentTask.case_id == case.id)).all()
    pending = max(
        (row for row in rows if is_supplement_root(row) and row.status in {"waiting_dep", "queued"}),
        key=lambda row: row.created_at,
        default=None,
    )
    if pending is not None:
        pending.input_ref = f"{SUPPLEMENT_TASK_MARKER}{resume_token}"
        pending.updated_at = now_iso()
        session.add(pending)
        session.commit()
        case.status = "analyzing"
        case.lifecycle_stage = "研究与证据分析"
        case.halted = False
        case.updated_at = now_iso()
        session.add(case)
        session.commit()
        notify_user(
            session,
            case.id,
            "补充材料已收下，并会并入已经排队的补件复核；复核开始时会读取案卷中的全部材料。",
            dedupe_key=f"resume:{case.id}:{resume_token}",
        )
        enqueue_ready(session, case.id, enqueue)
        return True

    dependencies = active_tasks(session, case.id, include_user_replies=False)
    case.status = "analyzing"
    case.lifecycle_stage = "研究与证据分析"
    case.halted = False
    case.updated_at = now_iso()
    session.add(case)
    session.commit()
    fact = add_task(
        session,
        case_id=case.id,
        agent_id="evidence",
        task_kind="fact_sorting",
        input_ref=f"{SUPPLEMENT_TASK_MARKER}{resume_token}",
        depends_on=[row.id for row in dependencies],
        status="waiting_dep" if dependencies else "queued",
        expected_output="只为新证据补充事实节点，不覆盖已有节点。",
        context_task_ids=[],
    )
    analysis = add_task(
        session,
        case_id=case.id,
        agent_id="evidence",
        task_kind="evidence_analysis",
        depends_on=[fact.id],
        expected_output="按全部证据重算缺口，不把对抗草稿当事实。",
        context_task_ids=[fact.id],
    )
    adversarial = add_task(
        session,
        case_id=case.id,
        agent_id="adversarial",
        task_kind="adversarial",
        depends_on=[analysis.id],
        expected_output="回应或维持主要质疑。",
        context_task_ids=[analysis.id],
    )
    review = add_task(
        session,
        case_id=case.id,
        agent_id="review",
        task_kind="review",
        depends_on=[adversarial.id],
        expected_output="给出 passed、reasons 和 gaps。",
        context_task_ids=[analysis.id, adversarial.id],
    )
    add_task(
        session,
        case_id=case.id,
        agent_id="efango",
        task_kind="efango_gate",
        depends_on=[review.id],
        expected_output="验收后决定出具交付件或继续挂起。",
        context_task_ids=[review.id],
    )
    if dependencies:
        # Task completion refreshes this barrier with any downstream tasks that
        # the current wave creates while it is running.
        enqueue_ready(session, case.id, enqueue)
        stage = "当前任务和它们派生的工作完成后"
    else:
        enqueue(fact.id)
        stage = "现在"
    notify_user(
        session,
        case.id,
        (
            f"补充材料《{latest.filename}》已收下。当前轮次可能已经读取旧案卷，"
            f"我已安排在{stage}单独重做事实梳理、证据复核和独立审查；不会把它算作当前轮已审。"
            if dependencies and latest is not None
            else (
                f"补充材料《{latest.filename}》已收下，我现在开始单独复核事实、证据和审查。"
                if latest is not None
                else "我已安排补件复核，重新检查事实、证据和审查。"
            )
        ),
        dedupe_key=f"resume:{case.id}:{resume_token}",
    )
    return True
