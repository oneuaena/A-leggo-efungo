"""Strategy rules stay candidate until a person verifies them."""

from __future__ import annotations

from uuid import uuid4

from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.models import Case, StrategyRule
from app.practice_areas import area_for_case


class StrategyError(Exception):
    pass


_SCENARIO_CANDIDATES: dict[str, tuple[str, str]] = {
    "illegal_dismissal": (
        "违法解除（2N）案核查连续12月薪资流水与民主/工会前置程序",
        (
            "审理以不胜任或业务调整为由的单方解除案件时，须核对是否具备连续 12 个月工资发放流水基数、"
            "考核制度民主公示与培训调岗记录、以及工会预先通知凭据。若核心链条未闭合则暂停出稿；"
            "社平工资三倍封顶与原件核对以 [待核验] 留示。本规则来自案件经验，未经人工审核不得视为已验证。"
        ),
    ),
    "overtime_no_contract": (
        "加班费及未签书面合同案区分二倍工资分段时效与系统排班印证",
        (
            "审查加班费及未签书面劳动合同二倍工资案件时，需核对入职日期及未签合同时段、"
            "区分《劳动争议调解仲裁法》第二十七条一年仲裁时效风险，并以考勤/门禁及主管排班指令互证未调休加班时长，"
            "纯个人自述不得闭合缺口。本规则来自案件经验，未经人工审核不得视为已验证。"
        ),
    ),
}

_DEFAULT_TITLE = "欠薪案在管理从属性证据不足时先补件再出方案"
_DEFAULT_BODY = (
    "当转账备注与工资性质不一致，或者缺少考勤、主管安排记录、连续发薪凭证时，"
    "审查应拒绝终稿并生成待办。补件后只重跑受影响的证据、对抗和审查，不覆盖已经完成的法规检索，"
    "除非审查明确要求重审。本规则来自案件经验，未经人工审核不得视为已验证。"
)


def active_verified_rules(session: Session, limit: int = 5, *, case: Case | None = None) -> list[dict]:
    """Return ONLY human-verified strategy rules. Candidate and rolled_back rules are never returned."""
    rows = session.exec(
        select(StrategyRule)
        .where(StrategyRule.status == "verified")
        .order_by(StrategyRule.reviewed_at.desc(), StrategyRule.created_at.desc())
    ).all()
    if case is not None:
        area = area_for_case(case).slug
        tags = set(case.dispute_tags or [case.case_type])
        rows = [row for row in rows if row.practice_area == area and row.region_code == case.region_code
                and (not row.dispute_tags or tags.intersection(row.dispute_tags))]
    selected = rows[: max(1, limit)]
    return [
        {
            "id": row.id,
            "title": (row.title or "")[:80],
            "body": (row.body or "")[:240],
            "source_case_id": row.source_case_id,
        }
        for row in selected
    ]


def propose_candidate(session: Session, case_id: str) -> StrategyRule:
    existing = session.exec(
        select(StrategyRule).where(
            StrategyRule.source_case_id == case_id,
            StrategyRule.status == "candidate",
        )
    ).first()
    if existing is not None:
        return existing
    case = session.get(Case, case_id)
    case_type = case.case_type if case is not None else "wage_arrears"
    area = area_for_case(case)
    if area.slug == "labor_dispute":
        title, body = _SCENARIO_CANDIDATES.get(case_type, (_DEFAULT_TITLE, _DEFAULT_BODY))
    else:
        title = f"{area.display_name}结案复盘"
        from app.services.litigation import case_deadlines, legal_elements, ordered_evidence

        evidence_count = len(ordered_evidence(session, case_id))
        element_count = len(legal_elements(session, case_id))
        deadline_count = len(case_deadlines(session, case_id))
        body = (f"结案时登记了 {element_count} 项要件、{evidence_count} 份证据与 {deadline_count} 个期间。"
                "请人工提炼可复用的核验步骤及适用范围，移除个人信息后审核 [待核验]。")
    rule = StrategyRule(
        id=str(uuid4()),
        title=title,
        body=body,
        status="candidate",
        source_case_id=case_id,
        practice_area=area.slug,
        region_code=case.region_code if case else "UNSET",
        dispute_tags=(case.dispute_tags or [case_type]) if case else [],
        created_at=now_iso(),
        reviewed_at=None,
    )
    session.add(rule)
    write_audit(
        session,
        case_id=case_id,
        actor="efango",
        action="strategy_proposed",
        payload={"id": rule.id, "status": "candidate", "case_type": case_type},
        commit=False,
    )
    session.commit()
    session.refresh(rule)
    return rule


def create_candidate(session: Session, *, title: str, body: str, source_case_id: str | None) -> StrategyRule:
    case = session.get(Case, source_case_id) if source_case_id else None
    rule = StrategyRule(
        id=str(uuid4()),
        title=title.strip(),
        body=body.strip(),
        status="candidate",
        source_case_id=source_case_id,
        practice_area=area_for_case(case).slug,
        region_code=case.region_code if case else "UNSET",
        dispute_tags=(case.dispute_tags or [case.case_type]) if case else [],
        created_at=now_iso(),
    )
    session.add(rule)
    write_audit(
        session,
        case_id=source_case_id,
        actor="user",
        action="strategy_proposed",
        payload={"id": rule.id, "status": "candidate"},
        commit=False,
    )
    session.commit()
    session.refresh(rule)
    return rule


def verify_rule(session: Session, rule_id: str) -> StrategyRule:
    rule = session.get(StrategyRule, rule_id)
    if rule is None:
        raise StrategyError("规则不存在")
    if rule.status != "candidate":
        raise StrategyError("只有候选规则可以审核通过")
    rule.status = "verified"
    rule.reviewed_at = now_iso()
    session.add(rule)
    write_audit(
        session,
        case_id=rule.source_case_id,
        actor="user",
        action="strategy_verified",
        payload={"id": rule.id},
        commit=False,
    )
    session.commit()
    session.refresh(rule)
    return rule


def rollback_rule(session: Session, rule_id: str) -> StrategyRule:
    rule = session.get(StrategyRule, rule_id)
    if rule is None:
        raise StrategyError("规则不存在")
    if rule.status not in {"candidate", "verified"}:
        raise StrategyError("当前状态不能回滚")
    rule.status = "rolled_back"
    rule.reviewed_at = now_iso()
    session.add(rule)
    write_audit(
        session,
        case_id=rule.source_case_id,
        actor="user",
        action="strategy_rolled_back",
        payload={"id": rule.id},
        commit=False,
    )
    session.commit()
    session.refresh(rule)
    return rule
