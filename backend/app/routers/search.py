"""Full-text case search and hybrid labor-law KB search endpoints."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from sqlmodel import Session, select

from app.db import session as open_session
from app.law_kb import browse_articles, has_verified_kb, list_kb_meta, region_coverage, search as kb_search
from app.models import Case, Evidence, FactNode, LegalCitation, Message
from app.practice_areas import area_for_case, list_areas

router = APIRouter(tags=["search"])


@router.get("/api/practice-areas")
def get_practice_areas() -> dict:
    """List every practice area and what it can honestly do today."""
    return {"practice_areas": list_areas()}


def _terms(query: str) -> list[str]:
    raw = (query or "").strip()
    if not raw:
        return []
    parts = [part.strip() for part in re.split(r"[\s,，、；;]+", raw) if part.strip()]
    if raw not in parts:
        parts.insert(0, raw)
    return list(dict.fromkeys(parts))


def _snippet(text: str, terms: list[str], radius: int = 90) -> tuple[int, str]:
    body = text or ""
    lowered = body.lower()
    best_pos = -1
    hits = 0
    for term in terms:
        t_low = term.lower()
        if not t_low:
            continue
        pos = lowered.find(t_low)
        if pos >= 0:
            hits += lowered.count(t_low)
            if best_pos < 0 or pos < best_pos:
                best_pos = pos
    if hits == 0:
        return 0, ""
    start = max(0, best_pos - radius // 2)
    end = min(len(body), best_pos + radius + len(terms[0]))
    window = body[start:end].replace("\n", " ").strip()
    if start > 0:
        window = "…" + window
    if end < len(body):
        window = window + "…"
    return hits, window


def search_evidence_snippets(session: Session, case_id: str, query: str, limit: int = 8) -> list[dict]:
    terms = _terms(query)
    rows = session.exec(select(Evidence).where(Evidence.case_id == case_id)).all()
    if not terms:
        return [
            {
                "evidence_id": row.id,
                "filename": row.filename,
                "source_kind": row.source_kind,
                "score": 1,
                "snippet": (row.raw_text or "")[:180].replace("\n", " "),
            }
            for row in rows[: max(1, limit)]
        ]
    scored: list[tuple[int, dict]] = []
    for row in rows:
        blob = f"{row.filename}\n{row.raw_text or ''}"
        hits, window = _snippet(blob, terms, radius=140)
        if hits <= 0:
            continue
        scored.append(
            (
                hits,
                {
                    "evidence_id": row.id,
                    "filename": row.filename,
                    "source_kind": row.source_kind,
                    "score": hits,
                    "snippet": window,
                },
            )
        )
    scored.sort(key=lambda item: -item[0])
    return [item for _, item in scored[: max(1, limit)]]


@router.get("/api/kb/search")
def search_kb(
    q: str = "",
    statute: str = "",
    topic: str = "",
    limit: int = 20,
    case_id: str | None = None,
) -> dict:
    region_code = "UNSET"
    area = area_for_case(None)
    if case_id:
        with open_session() as db:
            case = db.get(Case, case_id)
            if case is None:
                raise HTTPException(status_code=404, detail="案件不存在")
            region_code = case.region_code or "UNSET"
            area = area_for_case(case)
    if not has_verified_kb(area.slug):
        # Never serve another area's statutes. The UI gets the declared gap so it
        # can say plainly that this practice area has no verified knowledge base.
        return {
            "query": (q or "").strip(),
            "total": 0,
            "statutes": [],
            "topics": [],
            "practice_area": area.slug,
            "coverage_status": "no_knowledge_base",
            "reason": "no_knowledge_base",
            "coverage_notice": area.coverage_notice,
            **region_coverage(region_code, area.slug),
            "articles": [],
        }
    meta = list_kb_meta(region_code=region_code, practice_area=area.slug)
    q_clean = (q or "").strip()
    stat_clean = (statute or "").strip() or None
    topic_clean = (topic or "").strip() or None
    bounded = max(1, min(100, limit))
    if not q_clean and not stat_clean and not topic_clean:
        articles = browse_articles(limit=bounded, region_code=region_code, practice_area=area.slug)
    elif not q_clean:
        articles = browse_articles(statute=stat_clean, topic=topic_clean, limit=bounded, region_code=region_code, practice_area=area.slug)
    else:
        articles = kb_search(
            query=q_clean,
            topics=[topic_clean] if topic_clean else None,
            statute=stat_clean,
            limit=bounded,
            region_code=region_code,
            practice_area=area.slug,
        )
    return {
        "query": q_clean,
        "total": meta["total"],
        "statutes": meta["statutes"],
        "topics": meta["topics"],
        "practice_area": area.slug,
        "coverage_status": area.coverage_status,
        "coverage_notice": area.coverage_notice,
        **region_coverage(region_code, area.slug),
        "articles": articles,
    }


@router.get("/api/cases/{case_id}/search")
def search_case(case_id: str, q: str = "", scope: str = "all", limit: int = 40) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        terms = _terms(q)
        if not terms:
            return {"query": "", "scope": scope, "hits": []}
        hits: list[dict] = []
        valid_scopes = {part.strip() for part in scope.split(",") if part.strip()} or {"all"}
        include_all = "all" in valid_scopes

        if include_all or "evidence" in valid_scopes:
            for row in db.exec(select(Evidence).where(Evidence.case_id == case_id)).all():
                count, win = _snippet(f"{row.filename}\n{row.raw_text or ''}", terms)
                if count > 0:
                    hits.append(
                        {
                            "type": "evidence",
                            "id": row.id,
                            "title": row.filename,
                            "snippet": win,
                            "score": count + 2,
                            "created_at": row.created_at,
                            "meta": {"source_kind": row.source_kind, "mime": row.mime},
                        }
                    )

        if include_all or "facts" in valid_scopes:
            for row in db.exec(select(FactNode).where(FactNode.case_id == case_id)).all():
                count, win = _snippet(row.content, terms)
                if count > 0:
                    hits.append(
                        {
                            "type": "fact",
                            "id": row.id,
                            "title": f"{row.kind} · {row.event_time or '无时间标签'}",
                            "snippet": win,
                            "score": count + 1,
                            "created_at": row.created_at,
                            "meta": {"kind": row.kind, "evidence_ids": row.evidence_ids or []},
                        }
                    )

        if include_all or "citations" in valid_scopes:
            for row in db.exec(select(LegalCitation).where(LegalCitation.case_id == case_id)).all():
                blob = f"{row.statute_name} {row.article_no}\n{row.text}\n{row.conclusion}"
                count, win = _snippet(blob, terms)
                if count > 0:
                    hits.append(
                        {
                            "type": "citation",
                            "id": row.id,
                            "title": f"{row.statute_name} {row.article_no}",
                            "snippet": win,
                            "score": count + 1,
                            "created_at": row.created_at,
                            "meta": {"source": row.source, "needs_verification": row.needs_verification},
                        }
                    )

        if include_all or "messages" in valid_scopes or "war_room" in valid_scopes:
            for row in db.exec(select(Message).where(Message.case_id == case_id)).all():
                if not include_all and row.channel == "war_room" and "war_room" not in valid_scopes:
                    continue
                if not include_all and row.channel == "user" and "messages" not in valid_scopes:
                    continue
                count, win = _snippet(row.body, terms)
                if count > 0:
                    hits.append(
                        {
                            "type": "war_room" if row.channel == "war_room" else "message",
                            "id": row.id,
                            "title": f"{'讨论室' if row.channel == 'war_room' else '案件对话'} · {row.sender}",
                            "snippet": win,
                            "score": count,
                            "created_at": row.created_at,
                            "meta": {
                                "channel": row.channel,
                                "sender": row.sender,
                                "disagreement": row.disagreement,
                            },
                        }
                    )

        hits.sort(key=lambda item: (-item["score"], item["created_at"]))
        return {"query": q.strip(), "scope": scope, "hits": hits[: max(1, min(100, limit))]}
