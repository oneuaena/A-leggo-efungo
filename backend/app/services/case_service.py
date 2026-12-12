"""Read models into API payloads. Progress comes from task rows."""

from __future__ import annotations

from sqlmodel import Session, select
from sqlalchemy import func

from app.law_kb import region_coverage
from app.practice_areas import area_for_case, role_for_case, PARTY_ROLE_LABELS, documents_for_case
from app.services.analytics import case_parties
from app.services.litigation import ordered_evidence, stage_for_case
from app.services.validation import DRAFT_SECTIONS
from app.models import (
    ActionItem,
    AgentDefinition,
    AgentTask,
    Case,
    Evidence,
    FactNode,
    LegalCitation,
    Message,
)
from app.services.roster import case_roster

BAR_KINDS = {
    "事实梳理": ["fact_sorting"],
    "证据分析": ["evidence_analysis"],
    "法律研究": ["legal_research"],
    "对抗论证": ["adversarial"],
    "独立审查": ["review"],
}


def progress_map(tasks: list[AgentTask]) -> dict[str, int]:
    bars = {label: 0 for label in BAR_KINDS}
    for label, kinds in BAR_KINDS.items():
        matched = [task for task in tasks if task.task_kind in kinds]
        if not matched:
            continue
        latest = max(matched, key=lambda task: task.created_at)
        bars[label] = int(latest.progress or 0)
    return bars


def agent_panel(definitions: list[AgentDefinition], tasks: list[AgentTask]) -> list[dict]:
    panel = []
    for definition in definitions:
        mine = [task for task in tasks if task.agent_id == definition.slug]
        latest = max(mine, key=lambda task: task.created_at) if mine else None
        if definition.status == "disabled":
            runtime = "disabled"
        elif latest is None:
            runtime = "idle"
        elif latest.status == "done":
            runtime = "idle"
        else:
            runtime = latest.status
        panel.append(
            {
                "id": definition.id,
                "slug": definition.slug,
                "display_name": definition.display_name,
                "role": definition.role,
                "origin": definition.origin,
                "created_by": definition.created_by,
                "status": definition.status,
                "runtime": runtime,
                "last_task_status": latest.status if latest else None,
                "last_task_kind": latest.task_kind if latest else None,
                "progress": latest.progress if latest else 0,
                "disabled_by": definition.disabled_by,
            }
        )
    return panel


def unread_count(session: Session, case_id: str) -> int:
    return session.exec(select(func.count()).select_from(Message).where(
        Message.case_id == case_id, Message.channel == "user",
        Message.sender != "user", Message.read_at.is_(None),
    )).one()


def case_summary(session: Session, case: Case) -> dict:
    ready = bool(
        case.plan_markdown
        and case.application_markdown
        and case.status in {"approved", "archived"}
        and not case.region_reanalysis_required
    )

    last = session.exec(select(Message.created_at, func.substr(Message.body, 1, 140)).where(
        Message.case_id == case.id, Message.channel == "user",
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1)).first()
    area = area_for_case(case)
    role = role_for_case(case)
    coverage = region_coverage(getattr(case, "region_code", None), area.slug)
    return {
        "id": case.id,
        "title": case.title,
        "case_type": case.case_type,
        "practice_area": area.slug,
        "practice_area_name": area.display_name,
        "party_role": role,
        "party_role_name": PARTY_ROLE_LABELS[role],
        "procedural_stage": stage_for_case(case),
        "document_kinds": documents_for_case(case),
        "draft_sections": {
            kind: DRAFT_SECTIONS[kind] for kind in documents_for_case(case) if kind in DRAFT_SECTIONS
        },
        **coverage,
        "status": case.status,
        "lifecycle_stage": case.lifecycle_stage,
        "summary": case.summary,
        "origin": case.origin,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
        "last_message_at": last[0] if last else None,
        "last_message": last[1] if last else None,
        "unread_count": unread_count(session, case.id),
        "halted": bool(case.halted),
        "region_reanalysis_required": bool(case.region_reanalysis_required),
        "deliverables_ready": ready,
        "evidence_schedule_available": ready,
        "model_status": list(case.model_status or []),
    }


def case_detail(session: Session, case: Case) -> dict:
    tasks = session.exec(select(AgentTask).where(AgentTask.case_id == case.id)).all()
    evidence = ordered_evidence(session, case.id)
    facts = session.exec(select(FactNode).where(FactNode.case_id == case.id)).all()
    citations = session.exec(select(LegalCitation).where(LegalCitation.case_id == case.id)).all()
    actions = session.exec(select(ActionItem).where(ActionItem.case_id == case.id)).all()
    roster = case_roster(session, case.id)
    payload = case_summary(session, case)
    payload.update(
        {
            "progress": progress_map(list(tasks)),
            "parties": case_parties(session, case),
            "agents": agent_panel(roster, list(tasks)),
            "evidence": [
                {
                    "id": row.id,
                    "filename": row.filename,
                    "mime": row.mime,
                    "source_kind": row.source_kind,
                    "document_role": row.document_role,
                    "probative_review": row.probative_review or {},
                    "created_at": row.created_at,
                    "char_count": len(row.raw_text or ""),
                    "excerpt": (row.raw_text or "")[:280],
                }
                for row in evidence
            ],
            "facts": [
                {
                    "id": row.id,
                    "kind": row.kind,
                    "content": row.content,
                    "evidence_ids": row.evidence_ids or [],
                    "event_time": row.event_time,
                    "created_by_agent": row.created_by_agent,
                }
                for row in facts
            ],
            "citations": [
                {
                    "id": row.id,
                    "statute_name": row.statute_name,
                    "article_no": row.article_no,
                    "text": row.text,
                    "source": row.source,
                    "conclusion": row.conclusion,
                    "needs_verification": row.needs_verification,
                    "region_code": row.region_code,
                    "is_current_region": row.region_code == case.region_code,
                }
                for row in citations
            ],
            "actions": [
                {
                    "id": row.id,
                    "title": row.title,
                    "detail": row.detail,
                    "status": row.status,
                    "required_kind": row.required_kind,
                    "action_kind": row.action_kind,
                    "created_at": row.created_at,
                }
                for row in actions
            ],
        }
    )
    return payload
