"""Case routing and explicit, deterministic chat tools. No model calls or workflow tasks."""

import re

from fastapi import HTTPException
from sqlmodel import select

from app.law_kb import ARTICLE_REF, _normalize_article_refs, load_articles, search
from app.models import Evidence, Message
from app.practice_areas import (
    CASE_TYPE_LABELS, area_for_case, area_for_case_type, is_valid_case_type, roles_for_area,
)

_HINTS = (
    ("administrative_litigation", "行政诉讼|行政起诉|起诉行政机关"),
    ("administrative_reconsideration", "复议|行政处罚|行政许可|行政强制|政府信息公开|行政不作为|罚款决定|处罚决定|违法强拆|不履行法定职责|国家赔偿"),
    ("enforcement", "强制执行|执行异议|申请执行|被执行人"),
    ("criminal_defense", "刑事|刑法|取保候审|刑拘|逮捕"),
    ("social_security", "社保|社会保险|养老保险|养老金|工伤|医保"),
    ("wage_arrears", "欠薪|拖欠工资|工资没发|没发工资|工资未付"),
    ("illegal_dismissal", "违法辞退|被辞退|被开除|解除劳动合同|辞退赔偿"),
    ("overtime_no_contract", "加班|没签合同|未签合同|未签劳动合同"),
    ("general_labor", "劳动|工资|用人单位|工时"),
    ("intellectual_property", "专利|商标|著作权|版权"),
    ("corporate", "股权|股东|公司法|公司章程"),
    ("civil_family", "离婚|抚养|赡养|继承|婚姻"),
    ("civil_loan", "借贷|借条|欠条|借钱|借款|欠钱"),
    ("civil_property_consumer", "退款|退货|消费者|房产|商品房|物业|网购"),
    ("civil_tort", "侵权|交通事故|人身损害|名誉权|民法典|民事诉讼法"),
    ("contract_review", "审查合同|合同审查|审核合同|签约前"),
    ("civil_contract", "合同|违约|租房|押金|租赁"),
)


def chat_fields(text, requested_type, party_role):
    kind = requested_type or next((k for k, pattern in _HINTS if re.search(pattern, text)), "general_legal")
    if not is_valid_case_type(kind):
        raise HTTPException(422, "不支持的事项类型")
    area = area_for_case_type(kind)
    roles = roles_for_area(area.slug)
    if party_role and party_role not in roles:
        raise HTTPException(422, "我方立场与事项类型不匹配")
    return dict(case_type=kind, practice_area=area.slug, party_role=party_role or roles[0])


def references(case, text, limit):
    area = area_for_case(case)
    if not area.has_knowledge_base:
        return []
    names = {item["statute"] for item in load_articles(area.slug)}
    named = re.search(r"《([^》]+)》", text)
    statute = named[1] if named else next(
        (n for n in sorted(names, key=len, reverse=True) if n.removeprefix("中华人民共和国") in text), None
    )
    if statute and not any(statute in (n, n.removeprefix("中华人民共和国")) for n in names):
        return []
    article = re.search(ARTICLE_REF, text)
    label = _normalize_article_refs(re.sub(r"\s+", "", article[0])) if article else None
    return [row for row in search(
        query=text[:800], practice_area=area.slug, region_code=case.region_code, limit=limit,
        article=label, statute=statute,
    ) if (not label or row["article"] == label)
        and not row.get("needs_verification", True) and row.get("source_url")]


# These are prompts for collecting originals, never determinations of sufficiency.
_GUIDES = {
    "administrative_litigation": ("决定书或履职申请及回执、送达记录、救济告知页",
        "请写明哪个机关做了什么、何时得知，是否当场作出，有没有收到书面答复？\n先核对复议前置、受理机关和期限。不要因等待投诉回复而耽误救济。"),
    "social_security": ("参保缴费明细、待遇核定单、经办机构答复", "涉及哪个地区、险种和月份？先向经办机构核对记录并保留更正申请回执。"),
    "labor_dispute": ("劳动合同、排班考勤、工资流水和单位通知", "请补充入职及离职时间、工作地、争议月份和金额，按月核对差额。"),
    "civil_litigation": ("协议、收付款记录、沟通原件与损失凭据", "请补充双方约定、履行时间和希望对方做的事，保留书面协商记录。"),
    "criminal_defense": ("通知书、办案单位、羁押地点和时间记录", "目前在哪个程序阶段？涉及人身自由请尽快联系辩护律师或法律援助机构。"),
    "enforcement": ("生效文书、送达证明、履行记录及合法取得的财产线索", "生效和履行期限分别是什么时候，尚欠哪些义务？"),
    "corporate": ("登记信息、章程、出资凭证和会议记录", "你的身份是什么，哪项决议或登记需要核对？"),
    "intellectual_property": ("权属证明、授权范围、原始文件及带时间的使用记录", "请区分自己的权利来源、对方的具体行为及发生时间。"),
    "contract_review": ("合同完整版本、附件、修改记录及往来函件", "是否已签署？请指出需要协商的条款、付款节点和违约风险。"),
    "general_legal": ("原始通知、申请凭证、沟通记录和处理回执", "你希望对方停止、纠正或答复什么？请写明日期、对象和已经尝试的渠道。"),
}


def local_reply(db, case, text, mode):
    area = area_for_case(case)
    label = CASE_TYPE_LABELS.get(case.case_type, area.display_name)
    if mode == "statute":
        if not area.has_knowledge_base:
            return f"本地查法 · {label}\n本领域暂无已核验法规库（no_knowledge_base）。[待核验]"
        rows = references(case, text, 3)
        if not rows:
            return f"本地查法 · {label}\n本领域未找到匹配的已核验条文。请检查法律全名、条号和会话领域。[待核验]"
        results = [f"本地查法 · {label} · 匹配条文，个案适用待核验"]
        for row in rows:
            results.append(f"《{row['statute']}》{row['article']}\n{row['text']}\n施行日期 {row['effective_date']}\n{row['source_url']}")
        return "\n\n".join(results)

    files = db.exec(select(Evidence).where(Evidence.case_id == case.id, Evidence.source_kind != "user_chat_claim").order_by(Evidence.created_at)).all()
    previous = db.exec(select(Message.body).where(
        Message.case_id == case.id, Message.channel == "user", Message.sender == "user",
    ).order_by(Message.created_at.desc()).limit(20)).all()
    checklist, prompt = _GUIDES[area.slug]
    if area.slug == "administrative_litigation":
        context = case.summary + " ".join(previous)
        if "信息公开" in context:
            checklist = "公开申请原文、提交回执、答复全文和签收凭证"
            prompt = ("下一步请对照答复原文。是明确不予公开、要求补正、称信息不存在，还是尚未答复？"
                      "这些情况需要分别核对。请记录答复机关、文号、收到日期和你希望公开的具体内容。")
        elif "处罚" in context or "罚款" in context:
            checklist = "处罚决定书、事先告知、陈述申辩或听证记录、送达凭证和缴款记录"
            prompt = "请确认是否当场作出处罚，并写明机关全称、文号、收到日期和救济告知内容。"
        if "信息公开" in context or "处罚" in context or "罚款" in context:
            prompt += "请及时核对是否要先复议、向谁申请和期限，勿因等待投诉答复错过救济。"
    parts = [f"本地整理 · {label} · 按规则提取，需人工核对"]
    if files:
        parts.append("已收材料（仅表示提取状态）\n" + "\n".join(
            f"{i}. {row.filename} · {'有可检索文字' if row.raw_text.strip() else '未提取到文字，请核对原件'}"
            for i, row in enumerate(files[:20], 1)) + (f"\n共 {len(files)} 份，其余见案卷" if len(files) > 20 else ""))
    dates = []
    for name, source in [("你的陈述", "\n".join(previous)), *((f.filename, f.raw_text[:60000]) for f in files[:20])]:
        for match in re.finditer(r"(?:\d{4}[年./-])?\d{1,2}[月./-]\d{1,2}日?", source):
            sample = source[max(0, match.start()-9):match.end()+10].replace("\n", " ")
            dates.append(f"{name} · …{sample}…")
            if len(dates) == 6:
                break
        if len(dates) == 6:
            break
    if dates:
        parts.append("日期线索（请区分发生、知悉与送达时间）\n" + "\n".join(dates))
    parts.extend([f"请对照原件检查是否齐全\n{checklist}。", prompt])
    if area.slug == "administrative_litigation" and all(
        references(case, f"《行政复议法》第{num}条", 1) for num in (20, 23)
    ):
        parts.append("可切换到「法条检索」核对《行政复议法》第二十条和第二十三条，具体期限及例外须结合原件确认。")
    if not area.has_knowledge_base:
        parts.append("该领域暂无已核验法规库，法律依据 [待核验]。")
    return "\n\n".join(parts)
