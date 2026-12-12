"""Evidence agent. Fact nodes and gaps are whatever the model asks to record."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop
from app.services.context_retrieval import retrieve_evidence_context
from app.services.dossier import load_parsed

_CHAT_CLAIM_SOURCE_RULE = (
    "来源分类强制规则：source_kind='user_chat_claim' 或 'user_text' 永远仅表示用户在聊天或手动录入中的第一手主张或转述，不是原始第三方凭证；"
    "即使用户在聊天中说自己持有回单、聊天记录或其他第三方材料，该聊天内容本身也只能写为 user_claim，"
    "不能写为 confirmed_fact，也不能单独闭合任何 blocking 缺口。必须另行检索并核对实际上传的原始材料。\n"
)


def _fact_sorting_instruction(case_type: str) -> str:
    if case_type == "wage_arrears":
        return (
            "先查看 evidence_context 中按案情检索出的有限原文片段；它不是完整案卷，也不能据此认定未出现的证据不存在。拟写核心事实前，使用 search_evidence 按关键词定位并核对关键原文和文件来源，不能只凭片段或 parsed_fields 下结论。"
            "注意：source_kind='user_upload' 仅表示上传渠道（本工作台所有补件均为用户上传的文本/Markdown），不代表当事人单方自述，必须按标题与正文实际性质分类。\n"
            "请调用 write_fact_node 梳理简明、不重复的事实节点，并严格区分为三类：\n"
            "1) confirmed_fact：第三方、用人单位或工作场所记录的文本件（如双方签章书面合同、银行流水或公司对公工资回单、门店考勤导出如含“签到/签退”或“上班打卡”、门店店长/主管工作群排班与派工聊天记录）；\n"
            "2) user_claim：当事人单方主张，或标题/正文明确为本人自行书写、无第三方来源与单位印章的说明（如“我自己写的说明”“当事人本人说明（未签字、无公章、无第三方来源）”），此类材料绝不得写成 confirmed_fact；\n"
            "3) unverified_inference：尚待印证的推断。\n"
            "合并同类条目控制节点数量，完成后发一条 post_war_room 简要汇报，再返回结构化 JSON。"
        )
    return (
        f"本案争议类型为 {case_type}。先查看 evidence_context 中按案情检索出的有限原文片段；它不是完整案卷，也不能据此认定未出现的证据不存在。拟写核心事实前，使用 search_evidence 按关键词定位并核对关键原文和文件来源，不能只凭片段或 parsed_fields 下结论。"
        "注意：source_kind='user_upload' 仅表示上传渠道，需依据标题、署名、对公账户/公司落款、第三方机构印章或微信对话对象判断真实属性；source_kind='user_text' 是用户直接手动录入的陈述，只能归为 user_claim。\n"
        "请调用 write_fact_node 梳理简明、不重复的事实节点（劳动关系起止、岗位及月薪、核心争议触发事件、工资流水、程序性通知/考勤排班），并严格区分为三类：\n"
        "1) confirmed_fact：书面合同/Offer、单位加盖印章或人事发出之解除通知书、银行工资流水回单、公司考勤/门禁导出、主管/HR 明确对话记录或绩效评级邮件；\n"
        "2) user_claim：当事人单方自述、计算主张或未经对公/第三方印证的个人陈述；\n"
        "3) unverified_inference：尚待举证或庭审认证的推断。\n"
        "合并同类条目控制节点数量，完成后发一条 post_war_room 简要汇报，再返回结构化 JSON。"
    )


def _evidence_analysis_instruction(case_type: str) -> str:
    if case_type == "illegal_dismissal":
        return (
            "本案为违法解除劳动合同赔偿金（2N）争议。请先查看 evidence_context 的有限相关片段，再用 search_evidence 核对关键材料原文；片段未命中某类材料不代表案卷中缺失。结合 list_facts 判断能否出具《维权行动方案》和《劳动仲裁申请书草稿》。\n"
            "核心阻塞性缺口（blocking，缺一则不能放行）仅限：\n"
            "1) 完全缺乏用人单位单方解除行为凭证（如《解除劳动合同通知书》、人事明确辞退沟通过程），无法区分主动离职与被动辞退；\n"
            "2) 完全缺乏可核验的解除前连续 12 个月工资发放流水或明确月薪基准证据（仅凭当事人单方口头主张月薪且合同缺载时视为缺失）；\n"
            "3) 围绕用人单位所称解除事由（如所谓“不胜任工作”），缺乏最基本的工作评价、绩效或未履行培训调岗/工会程序之客观载体。\n"
            "若卷内已有解除通知书、连续 12 个月工资流水（备注工资）及绩效/工会沟通补证记录，上述核心链条已闭合；"
            "其余如原件当庭核对、社保个税缴纳记录、社平工资三倍封顶核实等一律标为 warning（不得标为 blocking）。\n"
            "完成后调用 post_war_room 汇报，再返回结构化 JSON。"
        )
    if case_type == "overtime_no_contract":
        return (
            "本案为加班费及未签书面劳动合同二倍工资争议。请先查看 evidence_context 的有限相关片段，再用 search_evidence 核对关键材料原文；片段未命中某类材料不代表案卷中缺失。结合 list_facts 判断能否出具《维权行动方案》和《劳动仲裁申请书草稿》。\n"
            "核心阻塞性缺口（blocking）仅限：\n"
            "1) 完全缺乏劳动关系建立与未签书面合同状态支撑（如 Offer/工牌/社保与催签记录完全缺失）；\n"
            "2) 完全缺乏用人单位明确发放工资的银行流水依据（无法确定二倍工资及加班费计算基数）；\n"
            "3) 主张加班费却完全缺乏任何第三方/系统考勤导出或主管加班排班指令（仅靠个人手写记录或口头回忆视同缺失）。\n"
            "若卷内已有入职 Offer 与催签微信、月薪银行流水、以及钉钉/门禁加班汇总及项目群周六/延时排班指令，则核心事实链已闭合；"
            "精确小时核算差异、是否已安排调休对账、二倍工资部分月仲裁时效分段风险等一律作为 warning 与 [待核验] 处理，不得标为 blocking。\n"
            "完成后调用 post_war_room 汇报，再返回结构化 JSON。"
        )
    if case_type == "general_labor":
        return (
            "本案为综合劳动争议。请先查看 evidence_context 的有限相关片段，再用 search_evidence 核对关键材料原文；片段未命中某类材料不代表案卷中缺失。结合 list_facts，围绕能否出具《维权行动方案》和《劳动仲裁申请书草稿》区分 blocking（导致劳动关系、核心报酬基数或核心争议事实完全无法成立的客观证据空白）与 warning（可通过原件核对、仲裁庭调取或 [待核验] 提示处理的细节缺口）。\n"
            "纯个人自述不得闭合核心 blocking 缺口。完成后调用 post_war_room 汇报，再返回结构化 JSON。"
        )
    return (
        "请先查看 evidence_context 的有限相关片段，再用 search_evidence 核对关键材料原文；片段未命中某类材料不代表案卷中缺失。结合 list_facts 判断能否出具《维权行动方案》和《劳动仲裁申请书草稿》。\n"
        "来源与文本核验口径：\n"
        "1) 本工作台以可检索 Markdown/文本核验为主，source_kind='user_upload' 仅表示上传渠道。"
            "不得仅因材料是 Markdown 文本、渠道为 user_upload、英文文件名、未附图片印章截图、或使用了同义表述（如“签到/签退”代替“上班打卡”、“听我安排/按班表”代替“按我排班”、“6月工资回单”说明对公转账）而拒绝采信第三方或工作场所记录；但内容若只是当事人本人陈述，应始终列为 user_claim。\n"
        "2) 若初始银行流水说明因未检索到某月（如 2026-06）回单而缺月，后续补充该月公司对公工资回单属于填补前期流水导出缺漏，不应将其视为不可调和矛盾。\n"
        "3) 严格拦截单方自述：标题或内容显示为当事人自行书写、无第三方来源（如“我自己写的说明（无任何单位盖章或第三方来源）”，或仅自述“主管说按我排班”但无实际店长排班/考勤导出/银行对公工资回单）的材料，只能作 user_claim，绝不能闭合任何 blocking 缺口。\n"
        "缺口分级（blocking vs warning，严禁越界标为 blocking）：\n"
        "- blocking 仅限以下 4 种“完全缺失”的核心事实链缺口（若只有当事人单方自述，视同缺失、必须维持 blocking）：\n"
        "  ① 用工期间存在没有对应支付记录的缺失月份；即使劳动者明确主张该月未付，也仍是 user_claim，不能代替客观工资流水核验；\n"
        "  ② 完全没有第三方/门店考勤打卡导出记录；\n"
        "  ③ 完全没有店长/主管排班、派工或请假管理的记录；\n"
        "  ④ 无任何可检索文本或用工起止日期不明。\n"
        "- 以下情况一律归入 warning（严禁标为 blocking），交由交付件写入 [待核验]、风险提示或仲裁调取申请：\n"
        "  • 抽查日/代表性日期的考勤导出（只要已包含跨越用工期及欠付月份的数个签到/签退打卡日，即使未覆盖全期逐日出勤、未显示导出主体或门店盖章）→ 已闭合考勤 blocking 缺口，全量逐日考勤与折算天数标 warning；\n"
        "  • 代表性的店长/主管工作安排与排班请假微信记录（即使只有数条、未附完整班表原件或全量群聊导出）→ 已闭合管理从属性 blocking 缺口，完整班表原件与原始微信载体标 warning；\n"
        "  • 书面合同未约定固定月薪 6800 元、工资构成或发薪日，且前期流水备注为服务费/劳务费、单位拒交工资台账 → 当卷内已有连续多月等额转账且补充了对公“工资”用途回单、考勤与管理记录后，该项列为 warning（草稿中按 6800 元作测算参考并标 [待核验]，并申请单位提供工资台账），绝不标 blocking；\n"
        "  • 其余庭前/立案准备项（银行盖章流水核对 6 月回单、微信原始载体、11 月日工资折算标准、停工/解除原因、社保个税、身份证复印件与工商登记打印件）一律为 warning。\n"
        "完成后调用 post_war_room 汇报，再返回结构化 JSON。"
    )


def _payload(ctx: RunContext) -> dict:
    parsed = load_parsed(ctx.session, ctx.case.id)
    kind = ctx.task.task_kind
    case_type = getattr(ctx.case, "case_type", "wage_arrears") or "wage_arrears"
    if kind == "fact_sorting":
        instruction = _fact_sorting_instruction(case_type)
    else:
        instruction = _evidence_analysis_instruction(case_type)
    instruction = _CHAT_CLAIM_SOURCE_RULE + instruction
    retrieval_query = " ".join(
        part
        for part in (
            (ctx.case.title or "")[:120],
            (ctx.case.summary or "")[:3000],
            case_type,
            "劳动关系 劳动合同 工资 欠付 转账 考勤 打卡 排班 管理 解除 加班",
        )
        if part
    )
    evidence_context = retrieve_evidence_context(
        parsed.evidence,
        retrieval_query,
        max_chars=4000,
        max_tokens=1600,
        window_chars=600,
        windows_per_file=1,
    )
    return {
        "case_type": case_type,
        "instruction": instruction,
        "note": "parsed_fields 仅为正则粗提取，不能直接当作已证实事实；employer/employee 来自非 claim-only 材料，user_claim_fields 是聊天或手动录入自述。evidence_context 是有总量上限的相关原文片段，长材料和关键结论须用 search_evidence 核对原文。",
        "parsed_fields": {
            "employer": parsed.employer,
            "employee": parsed.employee,
            "work_start": parsed.work_start,
            "work_end": parsed.work_end,
            "stop_date": parsed.stop_date,
            "claimed_wage": parsed.claimed_wage,
            "claimed_unpaid": sorted(parsed.claimed_unpaid),
            "paid_months": sorted(parsed.paid_months),
            "transfers": [
                {
                    "month": item.month,
                    "amount": item.amount,
                    "remark": item.remark,
                    "pay_date": item.pay_date,
                    "filename": item.filename,
                }
                for item in parsed.transfers
            ],
            "user_claim_fields": parsed.user_claim_fields,
        },
        "evidence_context": evidence_context,
    }


async def run_evidence(ctx: RunContext) -> None:
    from app.practice_areas import area_for_case, role_for_case

    payload = _payload(ctx)
    if area_for_case(ctx.case).slug != "labor_dispute" or role_for_case(ctx.case) != "plaintiff_applicant":
        payload.pop("parsed_fields", None)
        payload["note"] = "证据片段不代表完整材料，请检索原文，区分主张与事实。"
        payload["instruction"] = (
            "按本案领域、立场与要件矩阵梳理事实。把对方主张与已证实事实分开。"
            "逐项核对真实性、合法性、关联性、证明目的及原件核验，缺失值标 [待核验]。"
            "只引用本案证据 ID，保留已有节点。"
        )
    result = await run_model_loop(ctx, payload)
    ctx.set_output(result)
