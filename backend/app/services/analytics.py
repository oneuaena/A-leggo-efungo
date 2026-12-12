"""Deterministic case analytics: statute of limitations, tenure & N multiplier, coverage & trace."""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal
from typing import Protocol

from sqlmodel import Session, select

from app.models import ActionItem, Case, CaseParty, Evidence, FactNode, LegalCitation
from app.practice_areas import area_for_case
from app.services.dossier import load_parsed, open_major_challenges


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _add_one_year(start: date) -> date:
    try:
        return start.replace(year=start.year + 1)
    except ValueError:
        # Handle Feb 29 -> Feb 28 in non-leap year.
        return date(start.year + 1, 2, 28)


def _calendar_months(start: date, end: date) -> int:
    if end < start:
        return 0
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(0, months)


def _compute_n_multiplier(months: int, valid_span: bool) -> float:
    if not valid_span:
        return 0.0
    if months == 0:
        return 0.5
    full_years = months // 12
    rem_months = months % 12
    if rem_months >= 6:
        return float(full_years + 1)
    if rem_months > 0:
        return full_years + 0.5
    return float(full_years)


class AnalyticsPlugin(Protocol):
    def analyze(self, session: Session, case: Case) -> dict: ...


class LaborAnalyticsPlugin:
    def analyze(self, session: Session, case: Case) -> dict:
        parsed = load_parsed(session, case.id)
        # 1. Statute of limitations (一年仲裁时效 - 《劳动争议调解仲裁法》第二十七条)
        ref_str = parsed.stop_date or parsed.work_end
        ref_date = _parse_iso_date(ref_str)
        today = date.today()
        if ref_date is not None:
            deadline = _add_one_year(ref_date)
            days_remaining = (deadline - today).days
            if days_remaining < 0:
                sol_status = "expired"
            elif days_remaining <= 60:
                sol_status = "urgent"
            else:
                sol_status = "safe"
            sol_payload = {
                "reference_date": ref_date.isoformat(),
                "deadline": deadline.isoformat(),
                "days_remaining": days_remaining,
                "status": sol_status,
                "statute": "《劳动争议调解仲裁法》第二十七条",
                "note": (
                    "以停止用工或解除日为起算参考点按一年估算。如涉及追讨仍在履约期间欠薪、"
                    "书面催讨中断或二倍工资逐月起算，以仲裁庭具体认定为准 [待核验]。"
                ),
            }
        else:
            sol_payload = {
                "reference_date": None,
                "deadline": None,
                "days_remaining": None,
                "status": "unknown",
                "statute": "《劳动争议调解仲裁法》第二十七条",
                "note": "案卷尚未明确提取到停止用工日期或解除日期，暂不能估算仲裁时效截止日 [待核验]。",
            }

        # 2. Tenure & reference compensation (《劳动合同法》第四十七条)
        start_date = _parse_iso_date(parsed.work_start)
        end_date = _parse_iso_date(parsed.stop_date or parsed.work_end)
        valid_span = bool(start_date is not None and end_date is not None and end_date >= start_date)
        months_total = _calendar_months(start_date, end_date) if valid_span and start_date and end_date else 0
        n_multiplier = _compute_n_multiplier(months_total, valid_span)
        monthly_wage = parsed.claimed_wage
        if monthly_wage and monthly_wage > 0:
            n_amount = round(monthly_wage * n_multiplier, 2) if n_multiplier > 0 else None
            n_plus_1_amount = round(monthly_wage * (n_multiplier + 1), 2) if n_multiplier > 0 else None
            two_n_amount = round(monthly_wage * (n_multiplier * 2), 2) if n_multiplier > 0 else None
            daily_wage = round(monthly_wage / 21.75, 2)
            hourly_wage = round(monthly_wage / 21.75 / 8.0, 2)
        else:
            n_amount = None
            n_plus_1_amount = None
            two_n_amount = None
            daily_wage = None
            hourly_wage = None

        tenure_payload = {
            "work_start": parsed.work_start,
            "work_end": parsed.stop_date or parsed.work_end,
            "months_total": months_total if valid_span else None,
            "years_display": (
                f"{months_total // 12} 年 {months_total % 12} 个月" if valid_span else "待核验"
            ),
            "n_multiplier": n_multiplier,
            "monthly_wage": monthly_wage,
            "n_amount": n_amount,
            "n_plus_1_amount": n_plus_1_amount,
            "two_n_amount": two_n_amount,
            "daily_wage_2175": daily_wage,
            "hourly_wage_2175": hourly_wage,
            "is_reference_only": True,
            "note": (
                "依据《劳动合同法》第四十七条（满一年按一个月、六个月以上不满一年按一年、不满六个月按半个月），"
                "仅依据案卷粗提取的日期与主张月薪作参考测算；是否适用当地社平工资三倍封顶或月薪基数调整标 [待核验]。"
            ),
        }
        return {
            "employer": parsed.employer, "employee": parsed.employee, "venue": parsed.venue,
            "statute_of_limitations": sol_payload, "tenure": tenure_payload,
        }


def case_parties(session: Session, case: Case) -> list[dict]:
    rows = session.exec(select(CaseParty).where(CaseParty.case_id == case.id).order_by(CaseParty.id)).all()
    if rows or area_for_case(case).slug != "labor_dispute":
        return [row.model_dump() for row in rows]
    parsed = load_parsed(session, case.id)
    return [
        {"id": None, "name": name, "role_label": label, "entity_type": "unknown", "contact": "", "evidence_ids": []}
        for name, label in ((parsed.employee, "劳动者"), (parsed.employer, "用人单位")) if name
    ]


def _deadline(raw_date: str | None, months: int, label: str, note: str) -> dict:
    start = _parse_iso_date(raw_date)
    deadline = None
    if start:
        year_offset, month = divmod(start.month - 1 + months, 12)
        year = start.year + year_offset
        if year <= date.max.year:
            deadline = date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))
    remaining = (deadline - date.today()).days if deadline else None
    status = "unknown" if remaining is None else "expired" if remaining < 0 else "urgent" if remaining <= 60 else "safe"
    return {
        "reference_date": start.isoformat() if start else None,
        "deadline": deadline.isoformat() if deadline else None,
        "days_remaining": remaining, "status": status, "statute": label + " [待核验]", "note": note,
    }


class GenericAnalyticsPlugin:
    def analyze(self, session: Session, case: Case) -> dict:
        return {"statute_of_limitations": _deadline(None, 0, "适用法定期间", "起算、期限和例外 [待核验]。")}


class CivilAnalyticsPlugin:
    def analyze(self, session: Session, case: Case) -> dict:
        data = case.analysis_inputs or {}
        limitation = _deadline(data.get("awareness_date"), 36, "普通诉讼时效（三年参考）",
                               "起算、中止、中断及例外由律师核验 [待核验]。")
        maximum = _deadline(data.get("infringement_date"), 240, "最长保护期间（二十年参考）",
                            "以权益受损时间和实际法律适用为准 [待核验]。")
        amounts = {key: data.get(key) for key in ("principal", "contractual_interest", "contractual_penalty")}
        total = sum(Decimal(value) for value in amounts.values()) if all(value is not None for value in amounts.values()) else None
        return {
            "statute_of_limitations": limitation, "maximum_protection_period": maximum,
            "amounts": {**amounts, "claimed_total": str(total) if total is not None else None,
                        "note": "金额仅汇总用户录入的请求。利率、计息规则及违约金调整 [待核验]。"},
        }


class AdminAnalyticsPlugin:
    def analyze(self, session: Session, case: Case) -> dict:
        data = case.analysis_inputs or {}
        if case.case_type == "administrative_reconsideration":
            return {
                "statute_of_limitations": _deadline(
                    None, 0, "行政复议申请期限",
                    "结合知悉日期、法律规定、告知内容及例外核验申请期限 [待核验]。",
                ),
                "decision_known_date": data.get("decision_known_date"),
                "reconsideration_required": data.get("reconsideration_required"),
            }
        return {
            "statute_of_limitations": _deadline(data.get("decision_known_date"), 6, "直接起诉期限（六个月参考）",
                                               "应核验行政行为知悉日、法定例外和复议前置 [待核验]。"),
            "reconsideration_required": data.get("reconsideration_required"),
        }


class CriminalAnalyticsPlugin:
    def analyze(self, session: Session, case: Case) -> dict:
        data = case.analysis_inputs or {}
        return {
            "statute_of_limitations": _deadline(None, 0, "刑事程序期限", "羁押期限、审限和上诉期按文书及程序核验 [待核验]。"),
            "criminal_milestones": {
                "detained_date": data.get("detained_date"),
                "court_accepted_date": data.get("court_accepted_date"),
                "judgment_received_date": data.get("judgment_received_date"),
            },
        }


DEFAULT_ANALYTICS = GenericAnalyticsPlugin()
ANALYTICS_PLUGINS: dict[str, AnalyticsPlugin] = {
    "labor_dispute": LaborAnalyticsPlugin(),
    "civil_litigation": CivilAnalyticsPlugin(),
    "administrative_litigation": AdminAnalyticsPlugin(),
    "criminal_defense": CriminalAnalyticsPlugin(),
}


def build_case_analytics(session: Session, case_id: str) -> dict:
    case = session.get(Case, case_id)
    if case is None:
        raise LookupError("案件不存在")

    area = area_for_case(case)
    plugin = ANALYTICS_PLUGINS.get(area.slug, DEFAULT_ANALYTICS)
    evidence_rows = session.exec(
        select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.created_at)
    ).all()
    facts = session.exec(select(FactNode).where(FactNode.case_id == case_id)).all()
    citations = session.exec(
        select(LegalCitation).where(
            LegalCitation.case_id == case_id,
            LegalCitation.region_code == case.region_code,
        )
    ).all()
    open_actions = session.exec(
        select(ActionItem).where(ActionItem.case_id == case_id, ActionItem.status == "open")
    ).all()
    open_challenges = open_major_challenges(session, case_id)

    # 3. Evidence-Fact bidirectional coverage
    fact_counts = {
        "confirmed_fact": sum(1 for item in facts if item.kind == "confirmed_fact"),
        "user_claim": sum(1 for item in facts if item.kind == "user_claim"),
        "unverified_inference": sum(1 for item in facts if item.kind == "unverified_inference"),
    }
    links = []
    unlinked_ids = []
    for ev in evidence_rows:
        linked_fact_ids = [f.id for f in facts if ev.id in (f.evidence_ids or [])]
        links.append(
            {
                "evidence_id": ev.id,
                "filename": ev.filename,
                "char_count": len(ev.raw_text or ""),
                "fact_ids": linked_fact_ids,
            }
        )
        if not linked_fact_ids:
            unlinked_ids.append(ev.id)

    coverage_payload = {
        "evidence_count": len(evidence_rows),
        "parsed_evidence_count": sum(1 for e in evidence_rows if (e.raw_text or "").strip()),
        "fact_counts": fact_counts,
        "total_facts": len(facts),
        "citation_count": len(citations),
        "verified_citation_count": sum(
            1 for c in citations if c.source != "kb_miss" and not c.needs_verification
        ),
        "open_actions_count": len(open_actions),
        "open_challenges_count": len(open_challenges),
        "evidence_fact_links": links,
        "unlinked_evidence_ids": unlinked_ids,
    }

    return {
        "case_id": case.id,
        "case_type": case.case_type,
        "practice_area": area.slug,
        "analysis_inputs": case.analysis_inputs or {},
        "parties": case_parties(session, case),
        **plugin.analyze(session, case),
        "coverage": coverage_payload,
    }
