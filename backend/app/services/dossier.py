"""Deterministic reading of the dossier. Legal conclusions still have to be tied to the KB."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlmodel import Session, select

from app.models import Case, Evidence, FactNode, LegalCitation, Message

TRANSFER_RE = re.compile(
    r"转账日期：(\d{4}-\d{2}-\d{2})；对应月份：(\d{4}-\d{2})；金额：(\d+(?:\.\d+)?)元；备注：([^；\n]+)"
)
MAJOR_TAGS = {
    "missing_month_record",
    "no_attendance_no_management",
    "service_fee_not_wage",
    "vague_wage_standard",
}
WAGE_SOURCE_IDS = {"labor-law-50", "lcl-30", "wage-7", "wage-5", "wage-9", "labor-law-91", "lcl-85"}
CLAIM_ONLY_SOURCE_KINDS = {"user_chat_claim", "user_text"}


@dataclass
class Transfer:
    pay_date: str
    month: str
    amount: str
    remark: str
    evidence_id: str
    filename: str


@dataclass
class ParsedDossier:
    employer: str | None = None
    employee: str | None = None
    id_number: str | None = None
    phone: str | None = None
    address: str | None = None
    venue: str | None = None
    work_start: str | None = None
    work_end: str | None = None
    stop_date: str | None = None
    claimed_wage: int | None = None
    claimed_unpaid: set[str] = field(default_factory=set)
    user_claim_fields: dict[str, str] = field(default_factory=dict)
    transfers: list[Transfer] = field(default_factory=list)
    has_attendance: bool = False
    has_management: bool = False
    has_written_contract: bool = False
    wage_clause: str | None = None
    evidence: list[dict] = field(default_factory=list)

    @property
    def paid_months(self) -> set[str]:
        return {item.month for item in self.transfers}

    @property
    def has_service_fee_remark(self) -> bool:
        return any(("服务费" in item.remark or "劳务费" in item.remark) for item in self.transfers)

    @property
    def has_wage_remark(self) -> bool:
        return any("工资" in item.remark for item in self.transfers)


def month_range(start: str, end: str) -> list[str]:
    sy, sm, _ = [int(part) for part in start.split("-")]
    ey, em, _ = [int(part) for part in end.split("-")]
    months: list[str] = []
    year, month = sy, sm
    while (year, month) <= (ey, em):
        months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year += 1
            month = 1
    return months


def _first(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    if not match:
        return None
    return match.group(1).strip()


def parse_texts(evidence_rows: list[dict]) -> ParsedDossier:
    parsed = ParsedDossier(evidence=evidence_rows)
    for row in evidence_rows:
        text = row.get("raw_text") or ""
        filename = row.get("filename") or ""
        evidence_id = row.get("id") or ""
        is_user_claim_source = row.get("source_kind") in CLAIM_ONLY_SOURCE_KINDS
        if not is_user_claim_source and ("劳动合同" in filename or text.startswith("# 劳动合同")):
            parsed.has_written_contract = True
        employer = _first(r"甲方[:：]\s*(\S+)", text) or _first(r"(?:用人单位|付款账户户名)[:：]\s*(\S+)", text)
        employee = _first(r"乙方[:：]\s*(\S+)", text) or _first(r"(?:录用人|收款人|劳动者)[:：]\s*(\S+)", text)
        if employer:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("employer", employer)
            elif not parsed.employer or "甲方" in text:
                parsed.employer = employer
        if employee:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("employee", employee)
            elif not parsed.employee or "乙方" in text:
                parsed.employee = employee
        id_number = _first(r"(?:身份证号?)[:：]\s*([0-9Xx]{15,18})", text) or _first(r"身份证[:：]\s*(\S+)", text)
        phone = _first(r"联系电话[:：]\s*(\S+)", text)
        address = _first(r"住址[:：]\s*(\S+)", text)
        if id_number:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("id_number", id_number)
            else:
                parsed.id_number = id_number
        if phone:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("phone", phone)
            else:
                parsed.phone = phone
        if address:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("address", address)
            else:
                parsed.address = address
        venue = _first(r"履行地[:：]\s*([^\n]+)", text)
        if venue:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("venue", venue.strip())
            else:
                parsed.venue = venue.strip()
        window = re.search(
            r"用工期间[:：]\s*(20\d{2}-\d{2}-\d{2})\s*[至到]\s*(20\d{2}-\d{2}-\d{2})",
            text,
        )
        if window:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("work_start", window.group(1))
                parsed.user_claim_fields.setdefault("work_end", window.group(2))
            else:
                parsed.work_start, parsed.work_end = window.group(1), window.group(2)
        elif not parsed.work_start and not is_user_claim_source:
            joined = _first(r"(?:入职日期|签订日期)[:：]\s*(20\d{2}-\d{2}-\d{2})", text)
            if joined:
                parsed.work_start = joined
        stop_date = _first(r"停止用工日期[:：]\s*(20\d{2}-\d{2}-\d{2})", text)
        if stop_date:
            if is_user_claim_source:
                parsed.user_claim_fields.setdefault("stop_date", stop_date)
            else:
                parsed.stop_date = stop_date
        wage = _first(r"主张月工资[:：]\s*(\d+)", text) or (
            _first(r"(?:约定月工资|固定月税前工资为?|固定月薪)[:：]?\s*(\d+)", text)
            if parsed.claimed_wage is None
            else None
        ) or (
            _first(r"(?:我(?:的)?(?:月)?工资|月薪|工资标准)[:：为是]?\s*(?:人民币)?\s*(\d{3,8})", text)
            if is_user_claim_source and parsed.claimed_wage is None
            else None
        )
        if wage:
            parsed.claimed_wage = int(wage)
        unpaid_line = _first(r"欠付月份[:：]\s*([^\n]+)", text)
        if unpaid_line:
            for year, month in re.findall(r"(20\d{2})-(\d{2})", unpaid_line):
                parsed.claimed_unpaid.add(f"{year}-{month}")
        if not is_user_claim_source and "劳动报酬" in text:
            clause = _first(r"(劳动报酬不低于[^\n]+)", text)
            if clause:
                parsed.wage_clause = clause
        if not is_user_claim_source and re.search(r"上班打卡\s+\d{2}:\d{2}", text):
            parsed.has_attendance = True
        if not is_user_claim_source and "按我排班" in text:
            parsed.has_management = True
        if not is_user_claim_source:
            for match in TRANSFER_RE.finditer(text):
                parsed.transfers.append(
                    Transfer(
                        pay_date=match.group(1),
                        month=match.group(2),
                        amount=match.group(3),
                        remark=match.group(4).strip(),
                        evidence_id=evidence_id,
                        filename=filename,
                    )
                )
    return parsed


def evidence_dicts(rows: list[Evidence]) -> list[dict]:
    return [
        {
            "id": row.id,
            "filename": row.filename,
            "raw_text": row.raw_text or "",
            "source_kind": row.source_kind,
            "mime": row.mime,
        }
        for row in rows
    ]


def load_parsed(session: Session, case_id: str) -> ParsedDossier:
    rows = session.exec(select(Evidence).where(Evidence.case_id == case_id)).all()
    return parse_texts(evidence_dicts(list(rows)))


def compute_gaps(parsed: ParsedDossier) -> list[dict]:
    gaps: list[dict] = []
    has_non_claim_material = any(
        (item.get("raw_text") or "").strip() and item.get("source_kind") not in CLAIM_ONLY_SOURCE_KINDS
        for item in parsed.evidence
    )
    if not has_non_claim_material:
        gaps.append(
            {
                "code": "no_materials",
                "severity": "blocking",
                "detail": "案卷里还没有可检索的材料文本；聊天或手动录入陈述只能记录当事人主张，不能替代证据材料。",
            }
        )
        return gaps
    if parsed.work_start and parsed.work_end:
        # A month the worker specifically claims is unpaid is not a missing
        # payment receipt. Keep it in the user-claim/draft calculation, while
        # flagging only months that are neither evidenced as paid nor identified
        # as unpaid in the case materials.
        holes = [
            month
            for month in month_range(parsed.work_start, parsed.work_end)
            if month not in parsed.paid_months and month not in parsed.claimed_unpaid
        ]
        if holes:
            gaps.append(
                {
                    "code": "missing_pay_record",
                    "severity": "blocking",
                    "detail": "用工期间内下列月份尚未找到对应工资支付记录；劳动者关于欠付月份的主张仍需核对："
                    + "、".join(holes)
                    + "。工资发放链条还没有闭合。",
                }
            )
    else:
        gaps.append(
            {
                "code": "work_period_unclear",
                "severity": "blocking",
                "detail": "材料中没有可识别的用工起止日期，无法核算应发月份。",
            }
        )
    if not parsed.has_attendance:
        gaps.append(
            {
                "code": "no_attendance",
                "severity": "blocking",
                "detail": "缺少带上班打卡时间的考勤记录，难以证明争议期间实际提供了劳动。",
            }
        )
    if not parsed.has_management:
        gaps.append(
            {
                "code": "no_management",
                "severity": "blocking",
                "detail": "缺少主管排班或按排班安排日常工作的记录，对方可以否认劳动者接受用人单位管理。",
            }
        )
    if parsed.claimed_wage and not parsed.has_wage_remark:
        gaps.append(
            {
                "code": "wage_standard_unclear",
                "severity": "warning",
                "detail": f"主张月工资 {parsed.claimed_wage} 元目前主要来自聊天陈述；合同没有写明固定月工资，转账备注也还没有出现“工资”。",
            }
        )
    if parsed.has_service_fee_remark:
        gaps.append(
            {
                "code": "service_fee_label",
                "severity": "warning",
                "detail": "部分银行转账备注写的是服务费或劳务费，对方可能主张这些款项不是工资。",
            }
        )
    return gaps


def propose_facts(parsed: ParsedDossier) -> list[dict]:
    facts: list[dict] = []
    contract_ids = [
        item["id"]
        for item in parsed.evidence
        if item.get("source_kind") not in CLAIM_ONLY_SOURCE_KINDS
        and ("劳动合同" in (item.get("filename") or "") or (item.get("raw_text") or "").startswith("# 劳动合同"))
    ]
    if parsed.has_written_contract:
        facts.append(
            {
                "kind": "confirmed_fact",
                "content": (
                    f"{parsed.employer or '用人单位'}与{parsed.employee or '劳动者'}签有书面合同文本，"
                    f"履行地为{parsed.venue or '材料未写明'}。岗位、工时和劳动报酬的约定较为概括。"
                ),
                "evidence_ids": contract_ids,
                "event_time": parsed.work_start,
            }
        )
    if parsed.wage_clause:
        facts.append(
            {
                "kind": "confirmed_fact",
                "content": f"合同中的劳动报酬条款是：{parsed.wage_clause}",
                "evidence_ids": contract_ids,
                "event_time": None,
            }
        )
    for transfer in parsed.transfers:
        facts.append(
            {
                "kind": "confirmed_fact",
                "content": (
                    f"{transfer.pay_date} 由付款方向{parsed.employee or '劳动者'}转账 {transfer.amount} 元，"
                    f"对应月份 {transfer.month}，备注「{transfer.remark}」。"
                ),
                "evidence_ids": [transfer.evidence_id] if transfer.evidence_id else [],
                "event_time": transfer.pay_date,
            }
        )
    claim_ids = [
        item["id"]
        for item in parsed.evidence
        if "主张月工资" in (item.get("raw_text") or "") or "欠付月份" in (item.get("raw_text") or "")
    ]
    if parsed.claimed_wage or parsed.claimed_unpaid:
        months = "、".join(sorted(parsed.claimed_unpaid)) or "未列明"
        facts.append(
            {
                "kind": "user_claim",
                "content": (
                    f"劳动者主张月工资 {parsed.claimed_wage or '[待核验]'} 元，欠付月份为 {months}，"
                    f"并称因劳动报酬未及时支付而于 {parsed.stop_date or '[待核验]'} 停止提供劳动。"
                ),
                "evidence_ids": claim_ids,
                "event_time": parsed.stop_date,
            }
        )
    if parsed.has_attendance:
        attendance_ids = [
            item["id"]
            for item in parsed.evidence
            if item.get("source_kind") not in CLAIM_ONLY_SOURCE_KINDS
            and re.search(r"上班打卡\s+\d{2}:\d{2}", item.get("raw_text") or "")
        ]
        facts.append(
            {
                "kind": "confirmed_fact",
                "content": "考勤材料载明了可检索的上班打卡时间，覆盖陈述中的用工期间（含抽查日）。",
                "evidence_ids": attendance_ids,
                "event_time": parsed.work_start,
            }
        )
    if parsed.has_management:
        management_ids = [
            item["id"]
            for item in parsed.evidence
            if item.get("source_kind") not in CLAIM_ONLY_SOURCE_KINDS
            and "按我排班" in (item.get("raw_text") or "")
        ]
        facts.append(
            {
                "kind": "confirmed_fact",
                "content": "主管在微信中写明「按我排班」，并安排开店、收货、盘点等日常工作。",
                "evidence_ids": management_ids,
                "event_time": None,
            }
        )
    if parsed.has_service_fee_remark and not (parsed.has_wage_remark and parsed.has_attendance and parsed.has_management):
        facts.append(
            {
                "kind": "unverified_inference",
                "content": "部分转账备注为服务费或劳务费。在出现明确工资备注、考勤和管理安排之前，不能把这些转账直接认定为已发工资或已证明管理从属性。",
                "evidence_ids": [item.evidence_id for item in parsed.transfers if item.evidence_id],
                "event_time": None,
            }
        )
    if not parsed.has_attendance or not parsed.has_management:
        facts.append(
            {
                "kind": "unverified_inference",
                "content": "仅凭现有文本，还不能确认争议期间劳动者均按照用人单位的安排提供了劳动。",
                "evidence_ids": [item["id"] for item in parsed.evidence if item.get("id")],
                "event_time": None,
            }
        )
    return facts


def desired_challenges(parsed: ParsedDossier, gaps: list[dict]) -> list[dict]:
    codes = {gap["code"] for gap in gaps}
    items: list[dict] = []
    if "missing_pay_record" in codes:
        detail = next(gap["detail"] for gap in gaps if gap["code"] == "missing_pay_record")
        items.append(
            {
                "tag": "missing_month_record",
                "body": "对方可能主张：工资台账不连续，" + detail + " 在补上该月付款凭证之前，不能按完整工资链认定拖欠范围。",
            }
        )
    if "no_attendance" in codes or "no_management" in codes:
        items.append(
            {
                "tag": "no_attendance_no_management",
                "body": "对方可能主张：没有上班打卡记录，也没有主管安排日常工作的记录，转账更像是偶尔结算的服务费用，不能证明劳动者接受用人单位指挥管理。",
            }
        )
    if parsed.has_service_fee_remark and not (
        parsed.has_wage_remark and parsed.has_attendance and parsed.has_management
    ):
        remarks = sorted({item.remark for item in parsed.transfers if "服务费" in item.remark or "劳务费" in item.remark})
        items.append(
            {
                "tag": "service_fee_not_wage",
                "body": "对方可能主张：银行备注写的是"
                + "、".join(remarks)
                + "，这些款项是服务费或劳务费，不是工资。仅凭金额相同不能改变款项性质。",
            }
        )
    if "wage_standard_unclear" in codes:
        items.append(
            {
                "tag": "vague_wage_standard",
                "body": "对方可能主张：合同只写了不低于最低工资、按业绩核定，没有约定 固定月工资。聊天里的金额是单方说法。",
            }
        )
    return items


def open_major_challenges(session: Session, case_id: str) -> list[Message]:
    messages = session.exec(select(Message).where(Message.case_id == case_id)).all()
    addressed: set[str] = set()
    for item in messages:
        if not item.addresses_message_id:
            continue
        for part in str(item.addresses_message_id).split(","):
            cleaned = part.strip()
            if cleaned:
                addressed.add(cleaned)
    opened: list[Message] = []
    for message in messages:
        if message.channel != "war_room" or message.sender != "adversarial":
            continue
        if not message.disagreement:
            continue
        if message.id in addressed:
            continue
        opened.append(message)
    return opened


def review_decision(session: Session, case_id: str) -> dict:
    parsed = load_parsed(session, case_id)
    gaps = compute_gaps(parsed)
    blocking = [gap for gap in gaps if gap["severity"] == "blocking"]
    challenges = open_major_challenges(session, case_id)
    case = session.get(Case, case_id)
    region_code = case.region_code if case is not None else "UNSET"
    citations = session.exec(
        select(LegalCitation).where(
            LegalCitation.case_id == case_id,
            LegalCitation.region_code == region_code,
        )
    ).all()
    has_wage = any(
        (not item.needs_verification) and item.source in WAGE_SOURCE_IDS for item in citations
    )
    reasons: list[str] = []
    if blocking:
        reasons.append("关键证据链还有缺口：" + "；".join(gap["detail"] for gap in blocking))
    if challenges:
        reasons.append(
            "还有未回应的对方主要质疑："
            + "；".join(f"{item.disagreement_tag}" for item in challenges)
        )
    if not has_wage:
        reasons.append("知识库检索还没有形成可引用的工资支付义务条文，相关请求标[待核验]。")
    return {
        "passed": not blocking and not challenges and has_wage,
        "reasons": reasons,
        "gaps": gaps,
        "open_challenge_ids": [item.id for item in challenges],
        "has_wage_citation": has_wage,
    }


def actions_for_gaps(gaps: list[dict]) -> list[dict]:
    mapping = {
        "missing_pay_record": (
            "请补充缺失月份的工资支付记录",
            "file",
        ),
        "no_attendance": (
            "请补充考勤或上班打卡记录",
            "file",
        ),
        "no_management": (
            "请补充主管安排工作的记录",
            "file",
        ),
        "work_period_unclear": (
            "请书面确认用工起止日期",
            "text",
        ),
        "no_materials": (
            "请上传可检索的证据文本",
            "file",
        ),
    }
    actions = []
    for gap in gaps:
        if gap["severity"] != "blocking":
            continue
        title, kind = mapping.get(gap["code"], ("请补充能闭合证据链的材料", "file"))
        actions.append(
            {
                "action_kind": gap["code"],
                "title": title,
                "detail": gap["detail"] + " 你可以上传原件的可检索文本；演示案件也可以直接提交补充证据包。",
                "required_kind": kind,
            }
        )
    if not actions:
        actions.append(
            {
                "action_kind": "answer_challenges",
                "title": "请补充能回应对方质疑的材料",
                "detail": "独立审查认为主要质疑还没有被证据回应。请上传对应材料或书面说明。",
                "required_kind": "text",
            }
        )
    return actions


def existing_fact_keys(session: Session, case_id: str) -> set[tuple[str, str]]:
    rows = session.exec(select(FactNode).where(FactNode.case_id == case_id)).all()
    return {(row.kind, row.content) for row in rows}
