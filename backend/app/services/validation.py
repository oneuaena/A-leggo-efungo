"""Pydantic checks for facts, citations, actions, and deliverables."""

from __future__ import annotations

import hashlib
import re
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.law_kb import article_in_region, get_article, has_verified_kb, normalize_region_code
from app.models import Case, Evidence, FactNode, LegalCitation
from app.practice_areas import DEFAULT_PRACTICE_AREA, area_for_case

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

    def application_completeness_error(self) -> str | None:
        return arbitration_application_error(self.application_markdown)


def arbitration_application_error(text: str) -> str | None:
    applicant_match = re.search(
        r"(?m)^\s*(?:#{1,6}\s*)?(?:申请人(?:信息)?\s*(?:[：:]|\s*$)|申请人姓名\s*[：:])",
        text,
    )
    respondent_match = re.search(
        r"(?m)^\s*(?:#{1,6}\s*)?(?:被申请人(?:信息)?\s*(?:[：:]|\s*$)|被申请人名称\s*[：:])",
        text,
    )
    claims_match = re.search(r"(?m)^\s*(?:#{1,6}\s*)?仲裁请求(?:\s*[：:]|\s*$)", text)
    facts_match = re.search(r"(?m)^\s*(?:#{1,6}\s*)?事实与理由(?:\s*[：:]|\s*$)", text)
    evidence_match = re.search(
        r"(?m)^\s*(?:#{1,6}\s*)?证据(?:和证据来源|与证据来源|及证据来源)?(?:\s*[：:]|\s*$)",
        text,
    )
    if not applicant_match or not respondent_match or not claims_match or not facts_match or not evidence_match:
        return "申请书必须分列申请人、被申请人、仲裁请求、事实与理由、证据和证据来源。"

    applicant = text[applicant_match.start() : respondent_match.start()]
    respondent = text[respondent_match.start() : claims_match.start()]
    missing_fields = [
        label
        for label in ("姓名", "性别", "年龄", "职业", "工作单位", "通讯地址", "联系电话")
        if label not in applicant
    ]
    if not any(label in applicant for label in ("住所", "住址")):
        missing_fields.append("住所")
    if not any(label in respondent for label in ("住所", "住址", "地址")):
        missing_fields.append("用人单位住所")
    if not any(label in respondent for label in ("法定代表人", "主要负责人")):
        missing_fields.append("法定代表人或主要负责人")
    if "职务" not in respondent:
        missing_fields.append("负责人职务")
    if "证据来源" not in text[evidence_match.start() :]:
        missing_fields.append("证据来源")
    witnesses = re.search(r"证人(?:姓名和住所|姓名|住所)?\s*[：:]\s*([^\n]+)", text[evidence_match.start() :])
    if witnesses is None:
        missing_fields.append("证人姓名和住所，或明确写无证人")
    elif "无" not in witnesses.group(1) and not any(
        label in witnesses.group(1) for label in ("住所", "住址", "地址")
    ):
        missing_fields.append("证人住所，或明确写无证人")
    if missing_fields:
        return "申请书缺少法定信息字段（未知项请写[待核验]，不得编造）：" + "、".join(missing_fields)
    return None


PROCEDURAL_DRAFT_SECTIONS = {
    "property_preservation": ("申请人", "保全请求", "紧急性与理由", "财产线索", "担保材料"),
    "lawyer_investigation_order": ("申请人", "受调查单位", "拟调取材料", "无法自行取得的理由", "证明目的"),
    "evidence_preservation": ("申请人", "证据对象", "保全请求", "灭失风险", "证明目的"),
    "jurisdiction_objection": ("异议人", "管辖异议请求", "事实与理由", "证据"),
    "disclosure_extension": ("申请人", "延期举证请求", "截止日", "事实与理由", "证据"),
    "enforcement_application": ("申请执行人", "被执行人", "执行依据", "执行请求", "履行情况", "财产线索"),
    "appeal_points": ("原审裁判", "拟上诉请求", "逐项回应", "证据与程序问题"),
}
DRAFT_SECTIONS: dict[str, tuple[str, ...]] = {
    **PROCEDURAL_DRAFT_SECTIONS,
    "civil_complaint": ("原告", "被告", "诉讼请求", "事实与理由", "证据和证据来源", "证人姓名和住所"),
    "rights_action_plan": ("事项与目标", "事实与现有材料", "办理渠道", "期间与手续", "下一步行动", "风险与待核验事项"),
    "administrative_reconsideration": ("申请人", "被申请人", "行政行为", "复议请求", "事实与理由", "证据", "送达与期限"),
    "contract_negotiation": ("合同目标", "关键条款", "风险与分歧", "谈判建议", "待核验事项"),
    "compliance_review": ("业务事项", "现有材料", "合规风险", "处理建议", "待核验事项"),
    "corporate_resolution": ("公司信息", "会议及决议事项", "表决情况", "签署与程序", "待核验事项"),
    "ip_strategy": ("权利基础", "现有材料", "保护目标", "风险与策略", "待核验事项"),
    "administrative_claim": ("申请人或原告", "行政机关", "被诉行政行为", "请求", "事实与理由", "证据"),
    "defense_statement": ("答辩人", "答辩请求", "逐条回应", "事实与理由", "证据"),
    "evidence_cross_exam": ("质证对象", "真实性", "合法性", "关联性", "证明目的回应"),
    "criminal_defense_outline": ("罪名", "事实核查", "定罪证据", "量刑情节", "排非线索"),
    "clause_review": ("合同信息", "条款风险", "修改建议"),
    "matter_checklist": ("事项", "现有材料", "待核验事项"),
    "infringement_checklist": ("权利基础", "被比对对象", "证据", "待核验事项"),
}


def draft_completeness_error(kind: str, text: str, practice_area: str) -> str | None:
    if not text.strip().startswith(DISCLAIMER) or not text.strip().endswith(DISCLAIMER):
        return "文书须保留首尾免责声明"
    if kind == "arbitration_application":
        return arbitration_application_error(text)

    headings = list(re.finditer(r"(?m)^#{1,6} +([^\n]+?) *$", text))
    sections = {}
    for index, match in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        sections[match[1]] = text[match.end():end].strip().removesuffix(DISCLAIMER).strip()
    missing = [section for section in DRAFT_SECTIONS[kind] if not sections.get(section)]
    if missing:
        return "缺少文书栏目或正文（未知项写 [待核验]）：" + "、".join(missing)

    references = re.findall(r"第[ 	]*[零〇一二三四五六七八九十百千两0-9０-９]+[ 	]*条", text)
    if not has_verified_kb(practice_area):
        if sections.get("法律依据") != "[待核验]" or references:
            return "no_knowledge_base：法律依据须写 [待核验]，禁止引用未经核验的条文"
    elif references and practice_area != DEFAULT_PRACTICE_AREA:
        from app.law_kb import has_unverified_article_reference
        if has_unverified_article_reference(text, practice_area):
            return "文书须以《法规名称》第X条注明本领域已核验出处，其他依据请标注 [待核验]"
    elif references:
        from app.law_kb import known_article_labels
        if any(reference not in known_article_labels(practice_area) for reference in references):
            return "文书含有本领域法规库以外的条文编号"
    return None


def fact_stable_key(kind: str, content: str) -> str:
    digest = hashlib.sha1(content.strip().encode("utf-8")).hexdigest()[:16]
    return f"{kind}:{digest}"


def upsert_fact(session: Session, *, case_id: str, agent: str, raw: dict) -> dict:
    try:
        fact = FactWrite.model_validate(raw)
    except ValidationError as exc:
        return {"ok": False, "error": f"事实节点未通过校验：{exc.errors()[0]['msg']}"}
    evidence_ids = list(dict.fromkeys(fact.evidence_ids))
    referenced = (
        session.exec(
            select(Evidence).where(Evidence.case_id == case_id, Evidence.id.in_(evidence_ids))
        ).all()
        if evidence_ids
        else []
    )
    if len(referenced) != len(evidence_ids):
        return {"ok": False, "error": "事实节点引用了不存在或不属于本案的证据"}
    if fact.kind == "confirmed_fact":
        if not referenced:
            return {"ok": False, "error": "已确认事实必须引用本案中的非聊天证据材料"}
        claim_only = {"user_chat_claim", "user_text"}
        if any(row.source_kind in claim_only for row in referenced):
            return {"ok": False, "error": "聊天或手动录入陈述只能写入当事人主张，不能作为已确认事实的证据"}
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
        evidence_ids=evidence_ids,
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
    case = session.get(Case, case_id)
    area = area_for_case(case)
    if not has_verified_kb(area.slug):
        return {"ok": False, "reason": "no_knowledge_base", "error": "法律依据 [待核验]"}
    article = get_article(citation.kb_id, practice_area=area.slug)
    if article is None:
        write_audit(
            session,
            case_id=case_id,
            actor="research",
            action="citation_rejected",
            payload={"reason": "unknown_id", "kb_id": citation.kb_id},
        )
        return {"ok": False, "error": "知识库没有这个条目，不能写入已确认出处"}
    region_code = normalize_region_code(case.region_code if case is not None else None)
    if not article_in_region(article, region_code):
        write_audit(
            session,
            case_id=case_id,
            actor="research",
            action="citation_rejected",
            payload={"reason": "region_mismatch", "kb_id": citation.kb_id, "region_code": region_code},
        )
        return {"ok": False, "error": "该条文不适用于当前案件地点，未写入引用"}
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
        select(LegalCitation).where(
            LegalCitation.case_id == case_id,
            LegalCitation.region_code == region_code,
            LegalCitation.source == citation.kb_id,
        )
    ).first()
    if existing is not None:
        existing.statute_name = article["statute"]
        existing.article_no = article["article"]
        existing.text = article["text"]
        existing.conclusion = conclusion
        existing.needs_verification = needs_verification
        existing.created_at = now_iso()
        session.add(existing)
        session.commit()
        return {"ok": True, "id": existing.id, "skipped": True, "source": citation.kb_id}
    row = LegalCitation(
        id=str(uuid4()),
        case_id=case_id,
        region_code=region_code,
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
    case = session.get(Case, case_id)
    region_code = normalize_region_code(case.region_code if case is not None else None)
    rows = session.exec(select(LegalCitation).where(LegalCitation.case_id == case_id)).all()
    for row in rows:
        if row.region_code != region_code or row.source == "kb_miss" or row.needs_verification:
            continue
        article = get_article(row.source, practice_area=area_for_case(case).slug)
        if (
            article is None
            or not article_in_region(article, region_code)
            or article["text"] != row.text
            or article["article"] != row.article_no
        ):
            return f"已确认引用 {row.source} 与知识库不一致"
    return None
