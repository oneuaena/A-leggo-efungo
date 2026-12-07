"""Open a case wave and, after supplements, only the affected downstream tasks."""

from __future__ import annotations

from sqlmodel import Session, select

from app.clock import now_iso
from app.message_bus import notify_user
from app.models import AgentTask, Case
from app.services.tasks import add_task


def active_tasks(session: Session, case_id: str) -> list[AgentTask]:
    rows = session.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
    return [row for row in rows if row.status in {"queued", "running", "waiting_dep"}]


def ensure_intake(session: Session, case_id: str, enqueue) -> AgentTask:
    existing = session.exec(
        select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.task_kind == "efango_intake")
    ).first()
    if existing is not None:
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


def schedule_first_wave(session: Session, case_id: str, *, after_task_id: str | None = None) -> str:
    existing = session.exec(
        select(AgentTask).where(
            AgentTask.case_id == case_id,
            AgentTask.task_kind == "fact_sorting",
        )
    ).all()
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
        depends_on=[analysis.id],
        expected_output="只写入与知识库原文一致的法条引用编号。",
        context_task_ids=[analysis.id],
    )
    adversarial = add_task(
        session,
        case_id=case_id,
        agent_id="adversarial",
        task_kind="adversarial",
        depends_on=[research.id],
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


def schedule_supplement_wave(session: Session, case: Case, enqueue) -> None:
    if active_tasks(session, case.id):
        return
    from sqlmodel import select

    from app.models import Evidence

    evidence_rows = session.exec(select(Evidence).where(Evidence.case_id == case.id)).all()
    fresh = [row for row in evidence_rows if row.source_kind in {"supplement", "user_upload"}]
    latest = max(fresh, key=lambda row: row.created_at, default=None)
    resume_token = latest.id if latest is not None else "none"
    case.status = "analyzing"
    case.lifecycle_stage = "研究与证据分析"
    case.halted = False
    case.updated_at = now_iso()
    session.add(case)
    session.commit()
    notify_user(
        session,
        case.id,
        "补充材料我已经收下，证据复核、对抗复查和独立审查会从这里继续。"
        "已经完成的法规检索先保留，除非审查明确要求重审，否则不覆盖原来的结论。",
        dedupe_key=f"resume:{case.id}:{resume_token}",
    )
    fact = add_task(
        session,
        case_id=case.id,
        agent_id="evidence",
        task_kind="fact_sorting",
        status="queued",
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
    enqueue(fact.id)
