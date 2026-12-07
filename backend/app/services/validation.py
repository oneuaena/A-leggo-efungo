"""Pydantic checks for facts, citations, actions, and deliverables."""

from __future__ import annotations

import hashlib
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.law_kb import get_article
from app.models import FactNode, LegalCitation

DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核"


class FactWrite(BaseModel):
    kind: Literal["confirmed_fact", "user_claim", "unverified_inference"]
    content: str = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list)
    event_time: str | None = None


class CitationWrite(BaseModel):
    kb_id: str = Field(min_length=1)
    statute_name: str = Field(min_length=1)
    article_no: str = Field(min_length=1)
    text: str = Field(min_length=1)
    conclusion: str = ""
    needs_verification: bool = False


class ActionWrite(BaseModel):
    action_kind: str = Field(min_length=1)
    title: str = Field(min_length=1)
    detail: str = ""
    required_kind: Literal["file", "confirm", "text"] = "file"


class DeliverableWrite(BaseModel):
    plan_markdown: str = Field(min_length=1)
    application_markdown: str = Field(min_length=1)

    def disclaimer_present(self) -> bool:
        for document in (self.plan_markdown, self.application_markdown):
            stripped = document.strip()
            if not stripped.startswith(DISCLAIMER) or not stripped.endswith(DISCLAIMER):
                return False
        return True


def fact_stable_key(kind: str, content: str) -> str:
    digest = hashlib.sha1(content.strip().encode("utf-8")).hexdigest()[:16]
    return f"{kind}:{digest}"


def upsert_fact(session: Session, *, case_id: str, agent: str, raw: dict) -> dict:
    try:
        fact = FactWrite.model_validate(raw)
    except ValidationError as exc:
        return {"ok": False, "error": f"事实节点未通过校验：{exc.errors()[0]['msg']}"}
    stable = fact_stable_key(fact.kind, fact.content)
    existing = session.exec(
        select(FactNode).where(FactNode.case_id == case_id, FactNode.stable_key == stable)
    ).first()
    if existing is not None:
        return {"ok": True, "id": existing.id, "skipped": True, "stable_key": stable}
    row = FactNode(
        id=str(uuid4()),
        case_id=case_id,
        kind=fact.kind,
        content=fact.content.strip(),
        evidence_ids=list(fact.evidence_ids),
        event_time=fact.event_time,
        created_by_agent=agent,
        stable_key=stable,
        created_at=now_iso(),
    )
    session.add(row)
    session.commit()
    return {"ok": True, "id": row.id, "kind": row.kind, "skipped": False}


def commit_citation(session: Session, *, case_id: str, raw: dict) -> dict:
    """Write a citation only when the statute name, article number, and text match the KB."""
    try:
        citation = CitationWrite.model_validate(raw)
    except ValidationError as exc:
        write_audit(
            session,
            case_id=case_id,
            actor="research",
            action="citation_rejected",
            payload={"reason": "schema", "detail": exc.errors()[0]["msg"]},
        )
        return {"ok": False, "error": "法条引用未通过结构校验"}
    article = get_article(citation.kb_id)
    if article is None:
        write_audit(
            session,
            case_id=case_id,
            actor="research",
            action="citation_rejected",
            payload={"reason": "unknown_id", "kb_id": citation.kb_id},
        )
        return {"ok": False, "error": "知识库没有这个条目，不能写入已确认出处"}
    if (
        citation.statute_name != article["statute"]
        or citation.article_no != article["article"]
        or citation.text != article["text"]
    ):
        write_audit(
            session,
            case_id=case_id,
            actor="research",
            action="citation_rejected",
            payload={
                "reason": "kb_mismatch",
                "kb_id": citation.kb_id,
                "article_no": citation.article_no,
            },
        )
        return {"ok": False, "error": "法条编号或原文与知识库不一致，未写入已确认出处"}
    provenance_gap = bool(article.get("needs_verification")) or not article.get("source_url")
    needs_verification = bool(citation.needs_verification) or provenance_gap
    conclusion = citation.conclusion.strip()
    if needs_verification and "[待核验]" not in conclusion:
        conclusion = f"[待核验] {conclusion}".strip()
    existing = session.exec(
        select(LegalCitation).where(LegalCitation.case_id == case_id, LegalCitation.source == citation.kb_id)
    ).first()
    if existing is not None:
        return {"ok": True, "id": existing.id, "skipped": True, "source": citation.kb_id}
    row = LegalCitation(
        id=str(uuid4()),
        case_id=case_id,
        statute_name=article["statute"],
        article_no=article["article"],
        text=article["text"],
        source=article["id"],
        conclusion=conclusion,
        needs_verification=needs_verification,
        created_at=now_iso(),
    )
    session.add(row)
    session.commit()
    return {
        "ok": True,
        "id": row.id,
        "source": row.source,
        "statute_name": row.statute_name,
        "article_no": row.article_no,
        "skipped": False,
    }


def citations_match_kb(session: Session, case_id: str) -> str | None:
    rows = session.exec(select(LegalCitation).where(LegalCitation.case_id == case_id)).all()
    for row in rows:
        if row.source == "kb_miss" or row.needs_verification:
            continue
        article = get_article(row.source)
        if article is None or article["text"] != row.text or article["article"] != row.article_no:
            return f"已确认引用 {row.source} 与知识库不一致"
    return None
