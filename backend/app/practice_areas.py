"""Practice areas. A case belongs to exactly one area, and the area decides what
statute retrieval, deliverables and review gates are actually available.

The registry is deliberately conservative. Only ``labor_dispute`` ships a
verified statute knowledge base. Every other area is registered so a team pack
can be imported and organised, but it declares its own gaps instead of letting a
model improvise legal authority. A missing knowledge base must surface as a
notice, never as silence.
"""

from __future__ import annotations

from dataclasses import dataclass, field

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
        return self.knowledge_base is not None

    def allows_case_type(self, case_type: str) -> bool:
        return case_type in self.case_types

    def to_payload(self) -> dict:
        return {
            "slug": self.slug,
            "display_name": self.display_name,
            "summary": self.summary,
            "case_types": sorted(self.case_types),
            "default_case_type": self.default_case_type,
            "knowledge_base": self.knowledge_base,
            "coverage_status": self.coverage_status,
            "coverage_notice": self.coverage_notice,
            "has_knowledge_base": self.has_knowledge_base,
            "deliverables": list(self.deliverables),
            "routine_kinds": list(self.routine_kinds),
            "arbitration_application": self.arbitration_application,
        }


_LABOR_RULES = (
    "本案属于劳动争议领域。法律结论只能依据本地劳动法规知识库的检索结果，并写明法规名称和条文编号。",
    "仲裁时效、管辖地和地方工资支付规则必须单独核验，不得沿用历史条文或未核验的地方口径。",
    "仲裁申请书草稿会检查《劳动争议调解仲裁法》第二十八条要求的字段；未知信息标为「待核验」，不得补造。",
)

_NO_KB_RULES = (
    "本案所属领域尚未接入已核验的法规知识库。你不得凭记忆写出法条编号、条文原文、司法解释或判例。",
    "任何需要法律依据的结论都必须写成 [待核验]，并说明需要由执业律师核对哪部法律、哪个条文。",
    "你可以整理事实、证据目录、争点清单和文书结构，但不得输出法律意见或可直接提交的法律文书。",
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
    knowledge_base=None,
    coverage_status=COVERAGE_NONE,
    coverage_notice=(
        "合同审查领域尚未接入已核验的法规知识库（《民法典》合同编及相关司法解释未收录）。"
        "本领域只能做条款梳理、风险点标注和修改建议草稿，不得引用法条编号或输出法律意见；"
        "所有法律依据须由执业律师核对后补充。"
    ),
    deliverables=("clause_review",),
    agent_rules=_NO_KB_RULES,
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

CORPORATE = PracticeArea(
    slug="corporate",
    display_name="公司法务",
    summary="公司设立、股权结构、章程与日常合规事项的梳理与清单化。",
    case_types=frozenset({"corporate"}),
    default_case_type="corporate",
    knowledge_base=None,
    coverage_status=COVERAGE_NONE,
    coverage_notice=(
        "公司法务领域尚未接入已核验的法规知识库（《公司法》及相关监管规则未收录）。"
        "本领域只能做事项梳理、文件清单和流程节点提醒，不得引用法条编号或输出法律意见；"
        "所有法律依据须由执业律师核对后补充。"
    ),
    deliverables=("matter_checklist",),
    agent_rules=_NO_KB_RULES,
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

INTELLECTUAL_PROPERTY = PracticeArea(
    slug="intellectual_property",
    display_name="知识产权",
    summary="商标、专利、著作权事项的材料梳理与侵权比对清单。",
    case_types=frozenset({"intellectual_property"}),
    default_case_type="intellectual_property",
    knowledge_base=None,
    coverage_status=COVERAGE_NONE,
    coverage_notice=(
        "知识产权领域尚未接入已核验的法规知识库（《商标法》《专利法》《著作权法》及相关司法解释未收录）。"
        "本领域只能做材料梳理、比对清单和流程节点提醒，不得引用法条编号或输出法律意见；"
        "所有法律依据须由执业律师核对后补充。"
    ),
    deliverables=("infringement_checklist",),
    agent_rules=_NO_KB_RULES,
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

CRIMINAL_DEFENSE = PracticeArea(
    slug="criminal_defense",
    display_name="刑事辩护",
    summary="刑事案件的材料梳理、争点清单与辩护思路草稿。",
    case_types=frozenset({"criminal_defense"}),
    default_case_type="criminal_defense",
    knowledge_base=None,
    coverage_status=COVERAGE_NONE,
    coverage_notice=(
        "刑事辩护领域尚未接入已核验的法规知识库（《刑法》《刑事诉讼法》及相关司法解释未收录）。"
        "本领域只能做材料梳理、争点清单和辩护思路草稿，不得引用法条编号、量刑幅度或输出法律意见；"
        "所有法律依据须由执业律师核对后补充。"
    ),
    deliverables=("defense_outline",),
    agent_rules=_NO_KB_RULES,
    routine_kinds=("pending_actions_nudge", "dossier_health_check"),
)

PRACTICE_AREAS: dict[str, PracticeArea] = {
    area.slug: area
    for area in (
        LABOR_DISPUTE,
        CONTRACT_REVIEW,
        CORPORATE,
        INTELLECTUAL_PROPERTY,
        CRIMINAL_DEFENSE,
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
