"""Practice areas. A case belongs to exactly one area, and the area decides what
statute retrieval, deliverables and review gates are actually available.

The registry is deliberately conservative. Each area declares its verified scope. Areas without matching sources
surface the gap so the model cannot improvise legal authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PartyRole = Literal[
    "plaintiff_applicant", "defendant_respondent", "third_party", "defense_counsel", "non_litigation"
]
PARTY_ROLE_LABELS = {
    "plaintiff_applicant": "原告 / 申请人",
    "defendant_respondent": "被告 / 被申请人",
    "third_party": "第三人",
    "defense_counsel": "刑事辩护 / 嫌疑人方",
    "non_litigation": "非诉",
}
CASE_TYPE_LABELS = {
    "wage_arrears": "欠薪 / 劳务费定性", "illegal_dismissal": "违法解除",
    "overtime_no_contract": "加班 / 未签合同", "general_labor": "综合劳动争议",
    "civil_contract": "合同纠纷", "civil_loan": "民间借贷", "civil_tort": "侵权 / 交通事故",
    "civil_family": "婚姻家事", "civil_property_consumer": "房产 / 消费",
    "administrative_litigation": "行政诉讼", "administrative_reconsideration": "行政复议",
    "enforcement": "强制执行",
    "general_legal": "其他个人法律事务", "social_security": "社会保障",
}

# Knowledge-base coverage states. These are surfaced to the UI verbatim.
COVERAGE_VERIFIED = "verified"
COVERAGE_NONE = "no_knowledge_base"

# Case types that exist today. They are all labour-dispute subtypes and must
# keep working exactly as before.
LABOR_CASE_TYPES = frozenset(
    {"wage_arrears", "illegal_dismissal", "overtime_no_contract", "general_labor"}
)


@dataclass(frozen=True)
class PracticeArea:
    """One legal practice area and the capabilities that are really available."""

    slug: str
    display_name: str
    summary: str
    case_types: frozenset[str] = frozenset()
    default_case_type: str = ""
    knowledge_base: str | None = None
    knowledge_base_parts: tuple[str, ...] = ()
    coverage_status: str = COVERAGE_NONE
    coverage_notice: str = ""
    # Deliverables this area can actually produce through the review gate.
    deliverables: tuple[str, ...] = ()
    # Extra hard rules appended to every agent prompt working in this area.
    agent_rules: tuple[str, ...] = ()
    # Routines that make sense for this area; preset kinds only.
    routine_kinds: tuple[str, ...] = ()
    # Whether the arbitration-application field check applies.
    arbitration_application: bool = False

    @property
    def has_knowledge_base(self) -> bool:
        return self.coverage_status == COVERAGE_VERIFIED and self.knowledge_base is not None

    def allows_case_type(self, case_type: str) -> bool:
        return case_type in self.case_types

    def to_payload(self) -> dict:
        return {
            "slug": self.slug,
            "display_name": self.display_name,
            "summary": self.summary,
            "case_types": sorted(self.case_types),
            "default_case_type": self.default_case_type,
            "case_type_labels": {kind: CASE_TYPE_LABELS.get(kind, self.display_name) for kind in self.case_types},
            "party_roles": {role: PARTY_ROLE_LABELS[role] for role in roles_for_area(self.slug)},
            "knowledge_base": self.knowledge_base,
            "coverage_status": self.coverage_status,
            "coverage_notice": self.coverage_notice,
            "has_knowledge_base": self.has_knowledge_base,
            "deliverables": list(self.deliverables),
            "routine_kinds": list(self.routine_kinds),
            "arbitration_application": self.arbitration_application,
        }


_LABOR_RULES = (
    "本案属于劳动争议领域。法律结论只能依据本案已核验法规库的检索结果，并写明法规名称和条文编号。",
    "仲裁时效、管辖地和地方工资支付规则必须单独核验，不得沿用历史条文或未核验的地方口径。",
    "仲裁申请书草稿会检查《劳动争议调解仲裁法》第二十八条要求的字段；未知信息标为「待核验」，不得补造。",
)

_NO_KB_RULES = (
    "本案所属领域尚未接入已核验的法规知识库。你不得凭记忆写出法条编号、条文原文、司法解释或判例。",
    "任何需要法律依据的结论都必须写成 [待核验]，并说明需要由执业律师核对哪部法律、哪个条文。",
    "你可以整理事实、证据目录、争点清单和待律师复核文书草稿。",
)

_VERIFIED_RULES = (
    "条文引用须来自本领域已核验的检索结果，并标注法规名称和条文号。",
    "区分原文、案件事实与适用分析。未收录的司法解释、地方、特别法和历史版本标为 [待核验]。",
)

_LABOR_ROUTINES = ("limitation_watch", "pending_actions_nudge", "dossier_health_check")

LABOR_DISPUTE = PracticeArea(
    slug="labor_dispute",
    display_name="劳动争议",
    summary="欠薪、违法解除、加班费与未签劳动合同等劳动争议案件的全流程辅助。",
    case_types=LABOR_CASE_TYPES,
    default_case_type="wage_arrears",
    knowledge_base="labor_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice=(
        "已接入劳动争议法规库：包含《劳动法》《劳动合同法》《劳动争议调解仲裁法》相关条文、"
        "最高法劳动争议司法解释（二）全文、欠薪保障条例相关条文，以及广东和深圳已核对的部分工资支付条文。"
        "知识库不是完整法规库，地方工资标准、地方司法口径和个案适用条件仍需核查。"
    ),
    deliverables=("action_plan", "arbitration_application", "evidence_schedule"),
    agent_rules=_LABOR_RULES,
    routine_kinds=_LABOR_ROUTINES,
    arbitration_application=True,
)

CONTRACT_REVIEW = PracticeArea(
    slug="contract_review",
    display_name="合同审查",
    summary="商业合同的条款梳理、风险点标注与修改建议草稿。",
    case_types=frozenset({"contract_review"}),
    default_case_type="contract_review",
    knowledge_base="civil_law_kb.json",
    knowledge_base_parts=('第三编合同',),
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《民法典》合同编。合同编司法解释、特别法和个案中的合同效力须另行核验。",
    deliverables=("clause_review",),
    agent_rules=(*_VERIFIED_RULES, "合同审查应结合明确的合同条款、履行材料与当事人目标。"),
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

CORPORATE = PracticeArea(
    slug="corporate",
    display_name="公司法务",
    summary="公司设立、股权结构、章程与日常合规事项的梳理与清单化。",
    case_types=frozenset({"corporate"}),
    default_case_type="corporate",
    knowledge_base="corporate_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《公司法》。登记机关要求、监管规定、章程和个案程序须另行核验。",
    deliverables=("matter_checklist",),
    agent_rules=(*_VERIFIED_RULES, "核定章程、股东与表决材料，标明决议、登记和出资事项的适用条件。"),
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

INTELLECTUAL_PROPERTY = PracticeArea(
    slug="intellectual_property",
    display_name="知识产权",
    summary="商标、专利、著作权事项的材料梳理与侵权比对清单。",
    case_types=frozenset({"intellectual_property"}),
    default_case_type="intellectual_property",
    knowledge_base="ip_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《著作权法》《专利法》《商标法》。有效权利、期限、配套规则和司法解释须另行核验。",
    deliverables=("infringement_checklist",),
    agent_rules=(*_VERIFIED_RULES, "区分权利基础、授权范围、对方行为和权利状态。"),
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

CRIMINAL_DEFENSE = PracticeArea(
    slug="criminal_defense",
    display_name="刑事辩护",
    summary="刑事案件的材料梳理、争点清单与辩护思路草稿。",
    case_types=frozenset({"criminal_defense"}),
    default_case_type="criminal_defense",
    knowledge_base="criminal_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《刑法》（含修正案十二改动）及《刑事诉讼法》。司法解释、量刑指导和个案适用须另行核验。",
    deliverables=("defense_outline",),
    agent_rules=(*_VERIFIED_RULES, "核对辩护权限、证据与程序。未核验的量刑和定罪判断留待律师复核。"),
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

def _unverified_area(slug: str, label: str, summary: str, case_types: set[str], documents: tuple[str, ...]):
    return PracticeArea(
        slug=slug, display_name=label, summary=summary, case_types=frozenset(case_types),
        default_case_type=slug if slug in case_types else "civil_contract",
        coverage_notice=f"{label}尚未接入已核验法规库。法律依据与适用条件须标注 [待核验]。",
        deliverables=documents, agent_rules=_NO_KB_RULES, routine_kinds=_LABOR_ROUTINES,
    )


CIVIL_LITIGATION = PracticeArea(
    slug="civil_litigation",
    display_name="民商事诉讼",
    summary="合同、借贷、侵权、婚姻家事、房产及消费纠纷。",
    case_types=frozenset({"civil_contract", "civil_loan", "civil_tort", "civil_family", "civil_property_consumer"}),
    default_case_type="civil_contract",
    knowledge_base="civil_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《民法典》《民事诉讼法》。诉讼时效、管辖、司法解释、特别法和地方规定须另行核验。",
    deliverables=("civil_complaint", "defense_statement", "evidence_cross_exam"),
    agent_rules=_VERIFIED_RULES,
    routine_kinds=_LABOR_ROUTINES,
)
ADMINISTRATIVE_LITIGATION = PracticeArea(
    slug="administrative_litigation",
    display_name="行政诉讼 / 复议",
    summary="行政行为、复议前置与程序合法性核验。",
    case_types=frozenset({"administrative_litigation", "administrative_reconsideration"}),
    default_case_type="administrative_litigation",
    knowledge_base="admin_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录行政复议法及实施条例、行政诉讼法、行政处罚法、行政许可法、行政强制法和国家赔偿法。地方规定、司法解释、特别法和历史版本须另行核验。",
    deliverables=("administrative_claim", "defense_statement", "evidence_cross_exam"),
    agent_rules=(*_VERIFIED_RULES, "根据决定原件、送达和适用版本分别核对复议前置、管辖机关、申请期限和起诉期限。"),
    routine_kinds=_LABOR_ROUTINES,
)
ENFORCEMENT = PracticeArea(
    slug="enforcement",
    display_name="强制执行",
    summary="执行依据、生效情况、履行及财产线索核验。",
    case_types=frozenset({"enforcement"}),
    default_case_type="enforcement",
    knowledge_base="civil_law_kb.json",
    knowledge_base_parts=("第三编执行程序",),
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《民事诉讼法》执行程序编。相关司法解释、特别规定和执行口径须另行核验。",
    deliverables=("enforcement_application", "evidence_cross_exam"),
    agent_rules=(*_VERIFIED_RULES, "核对执行依据、生效时间、履行、财产线索和执行异议程序。"),
    routine_kinds=_LABOR_ROUTINES,
)
SOCIAL_SECURITY = PracticeArea(
    slug="social_security",
    display_name="社会保障",
    summary="社会保险参保、待遇、工伤与社保争议的材料和依据核验。",
    case_types=frozenset({"social_security"}),
    default_case_type="social_security",
    knowledge_base="social_security_law_kb.json",
    coverage_status=COVERAGE_VERIFIED,
    coverage_notice="收录《社会保险法》。地方缴费基数、待遇标准、行政程序和配套法规须另行核验。",
    deliverables=("rights_action_plan", "matter_checklist", "evidence_cross_exam"),
    agent_rules=_VERIFIED_RULES,
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

GENERAL_LEGAL = _unverified_area(
    "general_legal", "其他个人法律事务", "社会保障、教育、医疗、住房、隐私及其他个人权益事项。",
    {"general_legal"}, ("matter_checklist", "compliance_review"),
)

PRACTICE_AREAS: dict[str, PracticeArea] = {
    area.slug: area
    for area in (
        LABOR_DISPUTE,
        CONTRACT_REVIEW,
        CORPORATE,
        INTELLECTUAL_PROPERTY,
        CRIMINAL_DEFENSE,
        CIVIL_LITIGATION,
        ADMINISTRATIVE_LITIGATION,
        ENFORCEMENT,
        GENERAL_LEGAL,
        SOCIAL_SECURITY,
    )
}

DEFAULT_PRACTICE_AREA = LABOR_DISPUTE.slug

# Every case_type the platform accepts, derived from the areas so the two can
# never drift apart.
VALID_CASE_TYPES: frozenset[str] = frozenset(
    case_type for area in PRACTICE_AREAS.values() for case_type in area.case_types
)


def get_area(slug: str | None) -> PracticeArea | None:
    return PRACTICE_AREAS.get((slug or "").strip())


def area_for_case_type(case_type: str | None) -> PracticeArea:
    """Resolve the owning area of a case type.

    Unknown or missing case types fall back to the labour-dispute area so that
    rows written before practice areas existed keep their previous behaviour.
    """
    candidate = (case_type or "").strip()
    for area in PRACTICE_AREAS.values():
        if candidate in area.case_types:
            return area
    return LABOR_DISPUTE


def is_valid_case_type(case_type: str | None) -> bool:
    return (case_type or "").strip() in VALID_CASE_TYPES


def list_areas() -> list[dict]:
    return [PRACTICE_AREAS[slug].to_payload() for slug in PRACTICE_AREAS]


def area_rules_for_case_type(case_type: str | None) -> tuple[str, ...]:
    """Hard rules every agent must obey for this case type's area."""
    return area_for_case_type(case_type).agent_rules


def deliverable_kinds(case_type: str | None) -> tuple[str, ...]:
    return area_for_case_type(case_type).deliverables


def area_for_case(case) -> PracticeArea:
    if case is None:
        return LABOR_DISPUTE
    return get_area(getattr(case, "practice_area", None)) or area_for_case_type(case.case_type)


def roles_for_area(slug: str) -> tuple[PartyRole, ...]:
    if slug == "criminal_defense":
        return ("defense_counsel",)
    if slug in {"contract_review", "corporate", "general_legal"}:
        return ("non_litigation",)
    return ("plaintiff_applicant", "defendant_respondent", "third_party", "non_litigation")


def role_for_case(case) -> PartyRole:
    choices = roles_for_area(area_for_case(case).slug)
    return case.party_role if case.party_role in choices else choices[0]


def _primary_documents(case) -> tuple[str, ...]:
    area = area_for_case(case)
    role = role_for_case(case)
    if area is LABOR_DISPUTE:
        if role == "plaintiff_applicant":
            return ("plan", "application", "evidence_schedule")
        return ("defense_statement", "evidence_cross_exam")
    if role == "non_litigation":
        if area.slug == "contract_review":
            return ("clause_review", "contract_negotiation", "matter_checklist")
        if area.slug == "corporate":
            return ("matter_checklist", "compliance_review", "corporate_resolution")
        if area.slug == "intellectual_property":
            return ("infringement_checklist", "ip_strategy", "matter_checklist")
        return ("rights_action_plan", "matter_checklist")
    if area is CRIMINAL_DEFENSE:
        return ("criminal_defense_outline", "evidence_cross_exam")
    if role in {"defendant_respondent", "third_party"}:
        return ("defense_statement", "evidence_cross_exam")
    if area.slug == "administrative_litigation" and case.case_type == "administrative_reconsideration":
        return ("administrative_reconsideration", "rights_action_plan", "evidence_cross_exam")
    primary = tuple(doc for doc in area.deliverables if doc != "defense_statement")
    if area.slug == "administrative_litigation":
        return (*primary, "rights_action_plan")
    return primary


def documents_for_case(case) -> tuple[str, ...]:
    primary = _primary_documents(case)
    area = area_for_case(case)
    role = role_for_case(case)
    if role == "non_litigation":
        return primary
    if area.slug == "criminal_defense":
        return (*primary, "appeal_points", "evidence_preservation")
    if area.slug in {"civil_litigation", "administrative_litigation", "labor_dispute", "intellectual_property", "enforcement"}:
        procedural = ["property_preservation", "lawyer_investigation_order", "evidence_preservation",
                      "disclosure_extension", "enforcement_application", "appeal_points"]
        if role in {"defendant_respondent", "third_party"}:
            procedural.append("jurisdiction_objection")
        return tuple(dict.fromkeys((*primary, *procedural)))
    return primary


def is_legacy_applicant(case) -> bool:
    return area_for_case(case) is LABOR_DISPUTE and role_for_case(case) == "plaintiff_applicant"
