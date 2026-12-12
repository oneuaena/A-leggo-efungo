"""Procedure tracks, intake checks, and reference dates for civil and other matters."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import update
from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.models import Case, Evidence, LegalDeadline, LegalElement
from app.practice_areas import area_for_case, role_for_case

_TRACKS = {
    "civil_litigation": (
        ("pre_filing", "诉前评估"), ("filing_venue", "立案与管辖"), ("preservation", "保全 / 取证"),
        ("pleadings", "应诉答辩与质证"), ("hearing", "开庭"), ("judgment", "判决分析"), ("appeal_enforcement", "上诉 / 执行"),
    ),
    "criminal_defense": (
        ("investigation", "侦查"), ("prosecution_review", "审查起诉 / 阅卷"),
        ("trial_defense", "一审辩护"), ("criminal_appeal", "二审"),
    ),
    "administrative_litigation": (
        ("pre_filing", "前置程序核验"), ("filing_venue", "立案与管辖"),
        ("pleadings", "答辩与质证"), ("hearing", "开庭"), ("judgment", "裁判与救济"),
    ),
    "labor_dispute": (
        ("pre_filing", "仲裁前评估"), ("arbitration", "劳动仲裁"),
        ("trial_after_arbitration", "诉讼与救济"), ("enforcement", "执行"),
    ),
    "enforcement": (("enforcement_basis", "执行依据核验"), ("enforcement", "申请执行"), ("execution_followup", "执行跟进")),
}
_ADMIN_RECONSIDERATION_TRACK = (
    ("pre_filing", "复议申请准备"), ("filing_venue", "提交与受理"),
    ("pleadings", "答复与证据"), ("hearing", "审理与听证"), ("judgment", "复议决定与后续救济"),
)
_NON_LITIGATION_TRACK = (
    ("intake", "事项接收"), ("review", "事实与材料审查"),
    ("advice", "方案与建议"), ("implementation", "实施与跟进"),
)
_DEFAULT_TRACK = (("intake", "事项接收"), ("review", "材料审查"), ("followup", "办理与跟进"))

_ELEMENT_GROUPS = {
    "civil_litigation": ("请求权基础", "构成要件"),
    "criminal_defense": ("犯罪构成", "定罪证据链", "量刑情节", "排非线索"),
    "administrative_litigation": ("职权", "事实", "法律适用", "程序合法性"),
}
DEADLINE_RULES = {
    "civil_defense": ("民事答辩期", 15),
    "civil_appeal": ("民事判决上诉期", 15),
    "criminal_appeal": ("刑事判决上诉期", 10),
    "administrative_reconsideration": ("行政复议申请截止", None),
    "administrative_filing": ("行政起诉截止", None),
    "administrative_response": ("行政答复或补正截止", None),
    "disclosure": ("举证截止", None),
    "enforcement": ("申请执行期", None),
    "renewal": ("保全续封期", None),
}


def procedure_track(case: Case) -> tuple[tuple[str, str], ...]:
    if role_for_case(case) == "non_litigation":
        return _NON_LITIGATION_TRACK
    if case.case_type == "administrative_reconsideration":
        return _ADMIN_RECONSIDERATION_TRACK
    return _TRACKS.get(area_for_case(case).slug, _DEFAULT_TRACK)


def stage_for_case(case: Case) -> str:
    valid = {key for key, _ in procedure_track(case)}
    if case.procedural_stage in valid:
        return case.procedural_stage
    # Older non-litigation records used their area's litigation track.
    return procedure_track(case)[0][0]


def jurisdiction_checks(case: Case) -> list[dict]:
    area = area_for_case(case).slug
    profile = case.procedure_profile or {}
    checks = []

    def add(label: str, key: str, missing: str, present: str) -> None:
        value = profile.get(key)
        if value is None:
            checks.append({"item": label, "status": "needs_verification", "detail": missing + " [待核验]"})
        else:
            checks.append({"item": label, "status": "provided", "detail": present + " [待核验]", "entered_value": value})

    if area == "labor_dispute":
        add("劳动仲裁前置", "labor_arbitration_completed", "核对仲裁申请、裁决及送达",
            "确认仲裁覆盖的请求、法院受理条件及例外")
    if area == "administrative_litigation":
        add("被申请人或被告机关", "administrative_agency", "核对作出行为的机关及主体资格",
            "核对作出行为的机关及复议、诉讼主体资格")
        add("行政行为与送达", "administrative_action", "核对行为内容、形成日期和送达证明",
            "核对行政行为、文书和送达证明")
        add("复议办理情况", "reconsideration_status", "核对是否申请复议及决定送达情况",
            "核对复议受理、决定及送达材料")
        add("行政复议前置", "reconsideration_required", "核对行政行为、法定前置类型及救济告知",
            "核对前置判断及是否已完成复议")
    if area == "civil_litigation":
        clause = profile.get("arbitration_clause")
        add("仲裁协议", "arbitration_clause", "核对合同是否具有仲裁条款",
            "核对仲裁协议效力与争议范围，有效协议可能排除法院管辖" if clause
            else "核对合同及补充协议原件")
        add("专属管辖", "exclusive_venue", "核对纠纷是否属于专属管辖",
            "核对专属管辖条件及法院")
        add("被告住所地", "defendant_domicile", "补充被告住所地或主要办事机构",
            "核对住所地与级别管辖")
        add("合同履行地", "contract_performance_place", "补充约定及实际履行地",
            "核对协议管辖、实际履行与级别管辖")
    return checks


def element_groups(case: Case) -> tuple[str, ...]:
    return _ELEMENT_GROUPS.get(area_for_case(case).slug, ("争点", "证明事项"))


def advance_stage(session: Session, case: Case, expected: str, target: str) -> None:
    track = [key for key, _ in procedure_track(case)]
    current = stage_for_case(case)
    if current != expected or track.index(current) + 1 >= len(track) or track[track.index(current) + 1] != target:
        raise ValueError("只能从当前程序节点进入紧接的下一节点")
    stamp = now_iso()
    result = session.execute(
        update(Case).where(Case.id == case.id, Case.procedural_stage == case.procedural_stage, Case.status != "deleting")
        .values(procedural_stage=target, updated_at=stamp)
    )
    if result.rowcount != 1:
        raise ValueError("程序节点已变更，请刷新")
    write_audit(session, case_id=case.id, actor="user", action="procedure_stage_advanced",
                payload={"from": current, "to": target}, commit=False)
    session.commit()


def ordered_evidence(session: Session, case_id: str) -> list[Evidence]:
    return list(session.exec(select(Evidence).where(Evidence.case_id == case_id)
                             .order_by(Evidence.created_at, Evidence.id)).all())


def legal_elements(session: Session, case_id: str) -> list[LegalElement]:
    return list(session.exec(select(LegalElement).where(LegalElement.case_id == case_id)
                             .order_by(LegalElement.created_at, LegalElement.id)).all())


def valid_evidence_ids(session: Session, case_id: str, ids: list[str]) -> list[str]:
    unique = list(dict.fromkeys(ids))
    if unique and len(session.exec(select(Evidence.id).where(Evidence.case_id == case_id, Evidence.id.in_(unique))).all()) != len(unique):
        raise ValueError("引用的证据必须全部属于当前案卷")
    return unique


def calculate_due_date(kind: str, anchor: date | None, due: date | None) -> date:
    if due:
        return due
    if not anchor:
        raise ValueError("请提供依据文书核对的截止日或起算参考日")
    _, days = DEADLINE_RULES[kind]
    if days:
        return anchor + timedelta(days=days)
    if kind == "enforcement":
        year = anchor.year + 2
        try:
            return anchor.replace(year=year)
        except ValueError:
            return date(year, 2, 28)
    raise ValueError("请按实际文书录入截止日期并核验适用期间")


def deadline_payload(row: LegalDeadline, today: date) -> dict:
    return {
        **row.model_dump(), "label": DEADLINE_RULES[row.kind][0],
        "days_remaining": (date.fromisoformat(row.due_date) - today).days,
        "note": "期间起算、节假日顺延、例外及文书效力 [待核验]。",
    }


def case_deadlines(session: Session, case_id: str) -> list[LegalDeadline]:
    return list(session.exec(select(LegalDeadline).where(LegalDeadline.case_id == case_id)
                             .order_by(LegalDeadline.due_date, LegalDeadline.id)).all())


def queue_opponent_round(session: Session, case: Case, evidence: Evidence, *, commit: bool = True):
    from app.models import AgentTask
    from app.services.tasks import add_task

    if evidence.document_role == "own_material" or not evidence.raw_text.strip():
        return None
    existing = session.exec(select(AgentTask).where(
        AgentTask.case_id == case.id, AgentTask.task_kind == "opponent_round", AgentTask.input_ref == evidence.id
    )).first()
    if existing:
        return existing
    return add_task(session, case_id=case.id, agent_id="adversarial", task_kind="opponent_round",
                    input_ref=evidence.id, status="queued", commit=commit)


def record_deadline(session: Session, case: Case, *, kind: str, anchor: date | None, due: date | None) -> dict:
    try:
        due_date = calculate_due_date(kind, anchor, due)
    except OverflowError as exc:
        raise ValueError("日期超出有效范围") from exc
    row = LegalDeadline(id=str(uuid4()), case_id=case.id, kind=kind, due_date=due_date.isoformat(),
                        anchor_date=anchor.isoformat() if anchor else None, user_entered=due is not None)
    session.add(row)
    write_audit(session, case_id=case.id, actor="user", action="legal_deadline_recorded",
                payload={"deadline_id": row.id, "kind": kind}, commit=False)
    session.commit()
    return deadline_payload(row, date.today())
