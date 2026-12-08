"""Final documents. Refuses to run unless the review gate is actually closed."""

from __future__ import annotations

from sqlmodel import Session, select

from app.models import Case, Evidence, FactNode, LegalCitation
from app.law_kb import known_article_labels
from app.practice_areas import area_for_case, role_for_case
from app.services.dossier import load_parsed
from app.services.tasks import latest_task

DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核"


class DeliveryBlocked(Exception):
    """Review has not passed. No plan and no application may be issued."""


def _current_region_code(session: Session, case_id: str) -> str:
    case = session.get(Case, case_id)
    return case.region_code if case is not None else "UNSET"


def _current_citations(session: Session, case_id: str) -> list[LegalCitation]:
    return session.exec(
        select(LegalCitation).where(
            LegalCitation.case_id == case_id,
            LegalCitation.region_code == _current_region_code(session, case_id),
        )
    ).all()


def _must_pass(session: Session, case_id: str) -> dict:
    recorded = latest_task(session, case_id, ["review"])
    if recorded is None or not recorded.output_ref:
        raise DeliveryBlocked("还没有完成独立审查")
    import json

    try:
        payload = json.loads(recorded.output_ref)
    except json.JSONDecodeError as exc:
        raise DeliveryBlocked("审查结论无法读取") from exc
    if payload.get("passed") is not True or payload.get("model_decided") is not True:
        raise DeliveryBlocked("独立审查未由模型给出通过结论，不能出具维权方案或仲裁申请书")
    return payload


def _reject_invented_articles(plan: str, application: str) -> None:
    import re

    labels = set(re.findall(r"第[零一二三四五六七八九十百千]+条", f"{plan}\n{application}"))
    known = known_article_labels()
    unknown = sorted(label for label in labels if label not in known)
    if unknown:
        raise DeliveryBlocked("交付件含有知识库以外的条文编号：" + "、".join(unknown))


def accept_model_deliverables(session: Session, case_id: str, plan: str, application: str) -> dict:
    from app.services.validation import DeliverableWrite, citations_match_kb

    case = session.get(Case, case_id)
    if case is None or area_for_case(case).slug != "labor_dispute" or role_for_case(case) != "plaintiff_applicant":
        raise DeliveryBlocked("本案应使用对应领域与立场的文书类型")
    _must_pass(session, case_id)
    mismatch = citations_match_kb(session, case_id)
    if mismatch:
        raise DeliveryBlocked(mismatch)
    if not session.exec(
        select(LegalCitation).where(
            LegalCitation.case_id == case_id,
            LegalCitation.region_code == _current_region_code(session, case_id),
            LegalCitation.source == "arb-28",
            LegalCitation.needs_verification.is_(False),
        )
    ).first():
        raise DeliveryBlocked("缺少仲裁申请书必备事项的有效法条引用（arb-28）")
    _reject_invented_articles(plan, application)
    checked = DeliverableWrite.model_validate({"plan_markdown": plan, "application_markdown": application})
    if not checked.disclaimer_present():
        raise DeliveryBlocked("交付件缺少法定免责声明")
    completeness_error = checked.application_completeness_error()
    if completeness_error:
        raise DeliveryBlocked(completeness_error)
    return {"plan_markdown": checked.plan_markdown, "application_markdown": checked.application_markdown}


def _money(parsed) -> tuple[str, str]:
    monthly = parsed.claimed_wage
    unpaid_months = sorted(parsed.claimed_unpaid)
    if not monthly or not unpaid_months or not parsed.has_wage_remark:
        return (
            "[待核验]",
            "缺少足以逐月核对的月工资、欠付月份和支付记录，金额不能自动计算，须结合完整流水核验。",
        )
    total = round(monthly * len(unpaid_months), 2)
    note = (
        f"按当事人主张的月工资 {monthly} 元和 {len(unpaid_months)} 个欠付月份作整月粗估，参考值 {monthly}×{len(unpaid_months)}＝{total} 元。"
        "这没有核对各月应付、实付、部分月份和工资构成，金额须逐月与流水核对后再写入请求。"
    )
    return (str(total), note)


def generate(session: Session, case_id: str) -> dict:
    from app.services.validation import DeliverableWrite, citations_match_kb

    mismatch = citations_match_kb(session, case_id)
    if mismatch:
        raise DeliveryBlocked(mismatch)
    _must_pass(session, case_id)
    parsed = load_parsed(session, case_id)
    facts = session.exec(select(FactNode).where(FactNode.case_id == case_id)).all()
    citations = _current_citations(session, case_id)
    evidence = session.exec(select(Evidence).where(Evidence.case_id == case_id)).all()
    total, calc_note = _money(parsed)
    employer = parsed.employer or "[待核验]"
    employee = parsed.employee or "[待核验]"
    verified = [item for item in citations if item.source != "kb_miss"]
    quote_blocks = []
    for item in verified:
        flag = " [待核验]" if item.needs_verification else ""
        quote_blocks.append(
            f"### 《{item.statute_name}》{item.article_no}{flag}\n"
            f"知识库编号：{item.source}\n"
            f"> {item.text}\n\n"
            f"对照本案：{item.conclusion or '见条文原文，不另作扩张。'}"
        )
    fact_lines = []
    for fact in facts:
        label = {
            "confirmed_fact": "已记载",
            "user_claim": "当事人主张",
            "unverified_inference": "未经证实的推断",
        }.get(fact.kind, fact.kind)
        when = f"（{fact.event_time}）" if fact.event_time else ""
        fact_lines.append(f"- [{label}]{when} {fact.content}")
    evidence_lines = [
        f"- {item.filename}（{item.source_kind}）" for item in evidence
    ]
    plan = f"""{DISCLAIMER}

# 维权行动方案

## 案件
- 劳动者：{employee}
- 用人单位：{employer}
- 履行地：{parsed.venue or "[待核验]"}
- 用工期间：{parsed.work_start or "[待核验]"} 至 {parsed.work_end or "[待核验]"}
- 陈述的停止用工日期：{parsed.stop_date or "[待核验]"}

## 事实（按证据分类，不是最终认定）
{chr(10).join(fact_lines) or "- 尚无事实节点"}

## 请求思路
1. 在仲裁中请求确认双方存在劳动关系，并支付经逐月核算后的拖欠劳动报酬。规范依据见下文所引条文，不能脱离原文。
2. 欠付范围按当事人列明的月份处理。参考金额合计 {total} 元。{calc_note}
3. 未签书面合同二倍工资：{"材料中识别到书面合同文本，不宜直接依据《劳动合同法》第八十二条第一款提出；如对文本真实性有争议，标[待核验]。" if parsed.has_written_contract else "是否存在书面合同尚待核验；现阶段不得按未签合同事实直接计算二倍工资。"}
4. 经济补偿：只有在解除事由被认定为未及时足额支付劳动报酬时，才讨论《劳动合同法》第三十八条、第四十六条、第四十七条。该事由目前主要来自劳动者陈述，事实前提标[待核验]。年限若自 {parsed.work_start or "[待核验]"} 至 {parsed.stop_date or "[待核验]"}，超过六个月不满一年，规范上按一个月工资计算；月工资高于当地社平工资三倍时的封顶标准不在本知识库，标[待核验]。
5. 加付赔偿金取决于行政部门责令后仍不支付，见《劳动合同法》第八十五条。不要把加付写成已经当然发生。

## 程序
- 时效：引用《劳动争议调解仲裁法》第二十七条。若劳动关系于 {parsed.stop_date or "[待核验]"} 终止，应自终止之日起一年内申请仲裁。不要把《劳动法》第八十二条的六十日写成现行唯一时效。
- 管辖：履行地或用人单位所在地，见第二十一条。材料记载的履行地为 {parsed.venue or "[待核验]"}。
- 举证：工资支付记录、考勤由用人单位掌握的，可以援引第六条、第三十九条要求其提供。
- 是否属于终局裁决取决于请求金额是否不超过当地月最低工资标准十二个月。当地标准不在本知识库，标[待核验]。
- 也可以向劳动行政部门投诉拖欠劳动报酬，见第九条。投诉不代替仲裁时效。

## 建议步骤
1. 核对并复印劳动合同、银行流水、考勤和管理安排的原件。
2. 列出仍由单位掌握的工资台账、全量考勤，准备在仲裁中申请责令提供。
3. 在时效届满前向有管辖权的劳动争议仲裁委员会提交书面申请。
4. 正式提交前由执业律师复核请求金额、解除事由和终局裁决问题。

## 规范依据
{chr(10).join(quote_blocks) or "知识库没有形成可引用条文，全部标[待核验]。"}

## 证据目录
{chr(10).join(evidence_lines)}

{DISCLAIMER}
"""
    requests = [
        f"请求确认申请人与被申请人之间自 {parsed.work_start or '[待核验]'} 至 {parsed.stop_date or '[待核验]'} 存在劳动关系；",
        f"请求裁决被申请人支付拖欠劳动报酬（参考测算合计 {total} 元，折算口径标[待核验]）；",
        "请求裁决被申请人出具解除或终止劳动合同证明（仅当该项与本案事实相关并经律师核验后保留）。",
    ]
    application = f"""{DISCLAIMER}

# 劳动仲裁申请书（草稿）

申请人：{employee}
姓名：{employee}
性别：[待核验]
年龄：[待核验]
职业：[待核验]
工作单位：{employer}
身份证号：{parsed.id_number or "[待核验]"}
住所：{parsed.address or "[待核验]"}
通讯地址：{parsed.address or "[待核验]"}
联系电话：{parsed.phone or "[待核验]"}

被申请人：{employer}
名称：{employer}
住所：[待核验]
法定代表人或主要负责人姓名及职务：[待核验]

## 仲裁请求
{chr(10).join(f"{index}. {line}" for index, line in enumerate(requests, start=1))}

## 事实与理由
申请人主张其在被申请人处提供劳动，履行地为 {parsed.venue or "[待核验]"}。申请人主张月工资 {parsed.claimed_wage or "[待核验]"} 元，欠付月份为 {"、".join(sorted(parsed.claimed_unpaid)) or "[待核验]"}，并称于 {parsed.stop_date or "[待核验]"} 因劳动报酬未及时支付而停止提供劳动。

案卷当前记录的事实节点如下，来源、真实性、关联性和证明目的仍须逐项核对：
{chr(10).join(fact_lines) or "- 尚无事实节点 [待核验]"}

{calc_note}

申请人认为，用人单位应当按劳动合同约定和国家规定及时足额支付劳动报酬，工资至少每月支付一次，不得克扣或者无故拖欠。仲裁时效适用《劳动争议调解仲裁法》第二十七条；管辖适用第二十一条。与争议有关、由用人单位掌握的证据，用人单位应当提供。具体条文原文见下方引用，未检索到的事项标[待核验]。

## 规范引用
{chr(10).join(quote_blocks) or "[待核验]"}

## 证据和证据来源
{chr(10).join(evidence_lines)}
证人姓名和住所：[待核验；无证人时填写“无”]

此致
劳动合同履行地（{parsed.venue or "[待核验]"}）劳动争议仲裁委员会

申请人：{employee}
日期：以实际提交日为准

{DISCLAIMER}
"""
    documents = {"plan_markdown": plan.strip() + "\n", "application_markdown": application.strip() + "\n"}
    checked = DeliverableWrite.model_validate(documents)
    if not checked.disclaimer_present():
        raise DeliveryBlocked("交付件缺少法定免责声明")
    completeness_error = checked.application_completeness_error()
    if completeness_error:
        raise DeliveryBlocked(completeness_error)
    return documents


_CASE_TYPE_LABELS = {
    "wage_arrears": "拖欠劳动报酬 / 欠薪争议",
    "illegal_dismissal": "违法解除劳动合同赔偿金（2N）争议",
    "overtime_no_contract": "加班费及未签书面劳动合同二倍工资争议",
    "general_labor": "综合劳动争议",
}

_SOURCE_KIND_LABELS = {
    "initial": "案卷原始材料",
    "demo": "案卷原始材料",
    "supplement": "后续补强材料",
    "user_upload": "用户上传文件",
    "user_text": "在线录入文本",
    "user_chat_claim": "聊天陈述（当事人主张）",
}


def build_evidence_schedule(session: Session, case_id: str) -> str:
    """Build the 3rd deliverable: 《证据目录与举证质证提纲》 from approved case dossier."""
    from app.models import Case

    case = session.get(Case, case_id)
    if case is None:
        raise DeliveryBlocked("案件不存在")
    if case.status not in {"approved", "archived"} or not case.plan_markdown or not case.application_markdown:
        raise DeliveryBlocked("独立审查尚未通过，不能生成证据目录与举证质证提纲")

    parsed = load_parsed(session, case_id)
    evidence_rows = session.exec(
        select(Evidence).where(Evidence.case_id == case_id).order_by(Evidence.created_at)
    ).all()
    facts = session.exec(select(FactNode).where(FactNode.case_id == case_id)).all()
    citations = _current_citations(session, case_id)

    facts_by_ev: dict[str, list[FactNode]] = {}
    for fact in facts:
        for ev_id in fact.evidence_ids or []:
            facts_by_ev.setdefault(ev_id, []).append(fact)

    table_rows: list[str] = []
    detail_blocks: list[str] = []
    for idx, ev in enumerate(evidence_rows, start=1):
        code = f"E{idx}"
        raw = (ev.raw_text or "").strip()
        char_count = len(raw)
        kind_label = _SOURCE_KIND_LABELS.get(ev.source_kind, ev.source_kind)
        linked = facts_by_ev.get(ev.id, [])
        if linked:
            purpose = "；".join(item.content[:48] for item in linked[:2])
            if len(linked) > 2:
                purpose += f" 等 {len(linked)} 项事实"
        elif char_count == 0:
            purpose = "[待核验] 文本未成功抽出，待补交可检索原件"
        else:
            purpose = "待结合案情核对具体证明对象 [待核验]"
        cross_exam = (
            "[待核验] 当前材料无可用提取文本，请提交原件或清晰文本"
            if char_count == 0
            else "当庭拟出示原件/电子数据原始载体，核对形成时间、主体及连续性"
        )
        safe_purpose = purpose.replace("|", "｜").replace("\n", " ")
        table_rows.append(
            f"| {code} | 《{ev.filename}》 | {kind_label} | {char_count} 字 | {safe_purpose} |"
        )
        snippet = raw[:180].replace("\n", " ") + ("..." if len(raw) > 180 else "")
        fact_bullets = "\n".join(
            f"  - [{item.kind}] {item.content}" for item in linked[:5]
        ) or "  - 暂未直接挂接已确认事实节点 [待核验]"
        detail_blocks.append(
            f"### {code}. 《{ev.filename}》（{kind_label}，{char_count} 字）\n"
            f"- **主要摘录**：{snippet or '[待核验：无提取文本]'}\n"
            f"- **质证与核验要点**：{cross_exam}\n"
            f"- **对应事实节点**：\n{fact_bullets}"
        )

    unverified_items = [
        f"- [{fact.kind}] {fact.content}"
        for fact in facts
        if fact.kind in {"user_claim", "unverified_inference"}
    ]
    burden_notes = [
        "1. **用人单位掌握的证据**：考勤记录、排班表、工资发放台账、社保缴纳明细及解除决定审批/送达凭证等，通常由用人单位掌握；劳动者可依据《劳动争议调解仲裁法》第六条、第三十九条向仲裁庭申请责令被申请人提交，如无正当理由拒不提供，可主张依法承担不利后果。",
        "2. **电子证据真实性预案**：微信/钉钉聊天记录、手机银行流水导出件、考勤截图等，建议在庭前保留手机终端原始载体、完整连续的录屏或银行电子回单验证码，避免仅凭截屏孤证。",
    ]
    if citations:
        statute_list = "、".join(
            sorted({f"《{c.statute_name}》{c.article_no}" for c in citations if c.source != "kb_miss"})
        )
        if statute_list:
            burden_notes.append(f"3. **关联实体与程序法依据**：{statute_list}。")

    case_label = _CASE_TYPE_LABELS.get(case.case_type, case.case_type)
    table_text = "\n".join(table_rows) if table_rows else "| - | 暂无证据文件 | - | 0 字 | [待核验] |"
    schedule = f"""{DISCLAIMER}

# 证据目录与举证质证提纲

## 案件基础信息
- **案件标题**：{case.title}
- **案件类型**：{case_label}
- **劳动者**：{parsed.employee or "[待核验]"}
- **用人单位**：{parsed.employer or "[待核验]"}
- **履约/管辖地**：{parsed.venue or "[待核验]"}
- **证据总数**：{len(evidence_rows)} 份（已提取文本共 {sum(1 for e in evidence_rows if (e.raw_text or '').strip())} 份）

## 一、证据清单总表
| 编号 | 证据名称 | 材料来源 | 文本量 | 拟证明事项 / 关联事实 |
| --- | --- | --- | --- | --- |
{table_text}

## 二、逐项举证与质证准备说明
{chr(10).join(detail_blocks) or "- 暂无证据项"}

## 三、举证责任分配与调取证据建议
{chr(10).join(burden_notes)}

## 四、庭前待核验事项清单（风险自查）
{chr(10).join(unverified_items) if unverified_items else "- 暂无额外待核验当事人主张或推断，仍请核对全部证据原件。"}

{DISCLAIMER}
"""
    return schedule.strip() + "\n"


def build_litigation_draft(session: Session, case: Case, kind: str, *, round_sections: dict[str, str] | None = None) -> str:
    """Render only supplied case data. Unfilled fields remain explicitly unverified."""
    import re

    from app.practice_areas import documents_for_case
    from app.services.analytics import case_parties
    from app.services.artifact_versions import ArtifactServiceError
    from app.services.litigation import legal_elements, ordered_evidence
    from app.services.validation import DRAFT_SECTIONS

    if kind not in documents_for_case(case) or kind not in DRAFT_SECTIONS:
        raise ArtifactServiceError(404, "该文书类型不适用于当前案卷")

    def plain(value: str) -> str:
        value = " ".join(value.split())
        # Source text may contain article numbers. They must come from the
        # verified citation path before they can appear in a generated draft.
        return re.sub(r"第\s*[零〇一二三四五六七八九十百千两0-9０-９]+\s*条", "[条文待核验]", value)

    parties = case_parties(session, case)
    elements = legal_elements(session, case.id)
    evidence = ordered_evidence(session, case.id)
    evidence_list = "\n".join(f"- {plain(item.filename)}（{item.id}）" for item in evidence[:60])
    matrix = "\n".join(f"- {plain(item.element)}（举证：{plain(item.burden)}；证据：{'、'.join(item.evidence_ids) or '[待核验]'}）"
                       for item in elements[:25])
    values = {
        "事实与理由": matrix, "事实核查": matrix, "现有材料": evidence_list,
        "证据": evidence_list, "证据和证据来源": evidence_list,
        "质证对象": evidence_list, "事项": plain(case.title),
        "行政行为": plain((case.procedure_profile or {}).get("administrative_action", "")),
        "被诉行政行为": plain((case.procedure_profile or {}).get("administrative_action", "")),
        "行政机关": plain((case.procedure_profile or {}).get("administrative_agency", "")),
        "送达与期限": "[待核验]",
        "业务事项": plain(case.title), "合同目标": plain(case.title),
        "事项与目标": plain(case.title), "事实与现有材料": evidence_list,
    }
    for heading in ("原告", "被告", "答辩人", "申请人", "申请执行人", "被执行人", "行政机关"):
        names = [plain(party["name"]) for party in parties if heading == party["role_label"]]
        if names:
            values[heading] = "、".join(names) + "；地址、身份及联系方式 [待核验]"
    for key, label in (("authenticity_risk", "真实性"), ("legality_risk", "合法性"), ("relevance", "关联性")):
        values[label] = "\n".join(
            f"- {plain(item.filename)}：{plain(item.probative_review[key])}"
            for item in evidence[:60] if item.probative_review and item.probative_review.get(key)
        )
    for heading, value in (round_sections or {}).items():
        if value:
            values[heading] = plain(value) + " [待核验]"
    blocks = [f"## {heading}\n\n{values.get(heading) or '[待核验]'}" for heading in DRAFT_SECTIONS[kind]]
    return "\n\n".join([DISCLAIMER, *blocks, "## 法律依据\n\n[待核验]", DISCLAIMER])
