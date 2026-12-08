"""User-recorded procedure, issue matrix, and separately versioned drafts."""

from __future__ import annotations

import json
from datetime import date
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlmodel import select

from app.audit import write_audit
from app.db import session as open_session
from app.models import AgentTask, Case, Evidence, LegalElement
from app.services.artifact_versions import ArtifactServiceError, save_manual_version
from app.services.delivery import build_litigation_draft
from app.services.litigation import (
    advance_stage, case_deadlines, deadline_payload, element_groups, jurisdiction_checks,
    legal_elements, procedure_track, queue_opponent_round, record_deadline, stage_for_case, valid_evidence_ids,
)

router = APIRouter(prefix="/api/cases", tags=["litigation"])


class JurisdictionInputs(BaseModel):
    labor_arbitration_completed: bool | None = None
    reconsideration_required: bool | None = None
    arbitration_clause: bool | None = None
    exclusive_venue: str | None = Field(default=None, max_length=300)
    defendant_domicile: str | None = Field(default=None, max_length=300)
    contract_performance_place: str | None = Field(default=None, max_length=300)


class StageTransition(BaseModel):
    expected: str
    target: str


class ElementWrite(BaseModel):
    category: str = Field(min_length=1, max_length=50)
    claim_basis: str = Field(min_length=1, max_length=300)
    element: str = Field(min_length=1, max_length=700)
    burden: str = Field(min_length=1, max_length=300)
    evidence_ids: list[str] = Field(default_factory=list, max_length=50)
    coverage: Literal["unverified", "supported", "disputed", "missing"] = "unverified"


class EvidenceReview(BaseModel):
    authenticity_risk: str = Field(default="[待核验]", max_length=1200)
    legality_risk: str = Field(default="[待核验]", max_length=1200)
    relevance: str = Field(default="[待核验]", max_length=1200)
    original_status: Literal["unverified", "checked", "unavailable"] = "unverified"


class DeadlineWrite(BaseModel):
    kind: Literal["civil_defense", "civil_appeal", "criminal_appeal", "disclosure", "enforcement", "renewal"]
    anchor_date: date | None = None
    due_date: date | None = None


class DraftRequest(BaseModel):
    base_version_id: str | None = None


def _case(db, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if case is None or case.status == "deleting":
        raise HTTPException(404, "案件不存在")
    return case


def _evidence(db, case_id: str, evidence_id: str) -> Evidence:
    row = db.get(Evidence, evidence_id)
    if row is None or row.case_id != case_id:
        raise HTTPException(404, "证据不存在")
    return row


@router.get("/{case_id}/litigation")
def get_litigation(case_id: str) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        rounds = db.exec(select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.task_kind == "opponent_round")
                         .order_by(AgentTask.created_at.desc()).limit(30)).all()
        return {
            "track": [{"key": key, "label": label} for key, label in procedure_track(case)],
            "procedural_stage": stage_for_case(case),
            "jurisdiction_inputs": case.procedure_profile or {},
            "jurisdiction": jurisdiction_checks(case),
            "element_groups": element_groups(case),
            "elements": [row.model_dump() for row in legal_elements(db, case_id)],
            "deadlines": [deadline_payload(row, date.today()) for row in case_deadlines(db, case_id)],
            "rounds": [{"id": row.id, "evidence_id": row.input_ref, "status": row.status,
                        "result": json.loads(row.output_ref) if row.output_ref else None} for row in rounds],
        }


@router.put("/{case_id}/litigation/jurisdiction")
def update_jurisdiction(case_id: str, body: JurisdictionInputs) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        case.procedure_profile = {key: value for key, value in body.model_dump(exclude_none=True).items() if value != ""}
        db.add(case)
        write_audit(db, case_id=case_id, actor="user", action="jurisdiction_inputs_updated",
                    payload={"fields": sorted(case.procedure_profile)}, commit=False)
        db.commit()
        return {"jurisdiction": jurisdiction_checks(case)}


@router.post("/{case_id}/litigation/stage")
def set_stage(case_id: str, body: StageTransition) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        try:
            advance_stage(db, case, body.expected, body.target)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"procedural_stage": case.procedural_stage}


@router.put("/{case_id}/litigation/elements/{element_id}")
def save_element(case_id: str, element_id: str, body: ElementWrite) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        if body.category not in element_groups(case):
            raise HTTPException(422, "本案领域不支持该要件类别")
        try:
            ids = valid_evidence_ids(db, case_id, body.evidence_ids)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.coverage == "supported" and not ids:
            raise HTTPException(422, "有证据覆盖的要件须引用本案证据")
        row = db.get(LegalElement, element_id) if element_id != "new" else None
        if element_id != "new" and (row is None or row.case_id != case_id):
            raise HTTPException(404, "要件不存在")
        values = body.model_dump()
        values["evidence_ids"] = ids
        if row:
            row.sqlmodel_update(values)
        else:
            row = LegalElement(id=str(uuid4()), case_id=case_id, **values)
        db.add(row)
        write_audit(db, case_id=case_id, actor="user", action="legal_element_saved",
                    payload={"id": row.id, "evidence_ids": ids}, commit=False)
        db.commit()
        return row.model_dump()


@router.put("/{case_id}/litigation/evidence/{evidence_id}/review")
def review_evidence(case_id: str, evidence_id: str, body: EvidenceReview) -> dict:
    with open_session() as db:
        _case(db, case_id)
        row = _evidence(db, case_id, evidence_id)
        row.probative_review = body.model_dump()
        db.add(row)
        write_audit(db, case_id=case_id, actor="user", action="evidence_probative_reviewed",
                    payload={"id": row.id, "original_status": body.original_status}, commit=False)
        db.commit()
        return row.probative_review


@router.post("/{case_id}/litigation/rounds/{evidence_id}")
def start_round(case_id: str, evidence_id: str, request: Request) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        row = _evidence(db, case_id, evidence_id)
        task = queue_opponent_round(db, case, row)
        if task is None:
            raise HTTPException(422, "需要已提取文字的对方文书、反证或一审裁判书")
        if task.status in {"failed", "suspended"}:
            task.status = "queued"
            task.attempts = 0
            task.output_ref = ""
            db.add(task)
            db.commit()
        if task.status == "queued":
            request.app.state.engine.enqueue_task(task.id)
        return {"task_id": task.id, "status": task.status}


@router.post("/{case_id}/litigation/deadlines")
def create_deadline(case_id: str, body: DeadlineWrite) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        try:
            return record_deadline(db, case, kind=body.kind, anchor=body.anchor_date, due=body.due_date)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.post("/{case_id}/litigation/drafts/{document_kind}")
def make_draft(case_id: str, document_kind: str, body: DraftRequest) -> dict:
    with open_session() as db:
        case = _case(db, case_id)
        try:
            content = build_litigation_draft(db, case, document_kind)
            return save_manual_version(db, case, document_kind, base_version_id=body.base_version_id,
                                       content=content, source="dossier_draft")
        except ArtifactServiceError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc


@router.get("/{case_id}/litigation/dossier.pdf")
def export_evidence_pdf(case_id: str):
    from fastapi.responses import Response

    from app.services.evidence_export import build_pdf_dossier
    from app.services.files import ParseFailed

    with open_session() as db:
        case = _case(db, case_id)
        try:
            data = build_pdf_dossier(db, case)
        except (ParseFailed, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="evidence-dossier.pdf"'})


@router.get("/{case_id}/litigation/evidence/{evidence_id}/ledger")
def reconcile_evidence(case_id: str, evidence_id: str, start: date | None = None,
                       end: date | None = None, counterparty: str = "") -> dict:
    from app.services.evidence_export import evidence_original
    from app.services.files import ParseFailed
    from app.services.ledger import reconcile

    with open_session() as db:
        _case(db, case_id)
        path = evidence_original(_evidence(db, case_id, evidence_id))
        if path is None:
            raise HTTPException(404, "原件文件不存在")
        try:
            return reconcile(path, start=start, end=end, counterparty=counterparty)
        except (ParseFailed, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
