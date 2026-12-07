"""Adversarial agent. Challenges are the model's tool calls, not a local checklist."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop


def _adversarial_instruction(case_type: str) -> str:
    if case_type == "illegal_dismissal":
        return (
            "本案为违法解除（2N）争议。先调用 list_challenges、list_facts 和 list_evidence 核对尚未撤回的质疑和全部证据（必要时可用 search_evidence）。\n"
            "1. 提出质疑（disagreement=true）应聚焦 2-4 条实质性抗辩要点："
            "单位单方解除事由是否具备制度依据及不胜任培训/调岗前置程序、是否履行事先通知工会程序、连续 12 个月工资发放基数是否具备银行流水实证、交接行为会否被曲解为协商或自行离职。\n"
            "2. 补证复核与撤回口径：当卷内已补齐连续 12 个月工资流水及年度绩效 A 评级/无工会通知等客观文本记录时，"
            "必须调用 post_war_room(..., disagreement=false, addresses_message_ids=[...]) 逐一或批量撤回或限缩已闭合的质疑。\n"
            "3. 纯当事人自述且无新第三方证据时，绝对不得撤回质疑。完成后返回 JSON。"
        )
    if case_type == "overtime_no_contract":
        return (
            "本案为加班费及未签书面合同二倍工资争议。先调用 list_challenges、list_facts 和 list_evidence 核对尚未撤回的质疑和全部证据（必要时可用 search_evidence）。\n"
            "1. 提出质疑（disagreement=true）应聚焦 2-4 条实质性抗辩要点："
            "未签书面合同究竟系单位故意拖延抑或劳动者原因、二倍工资超过一年仲裁时效部分如何分段起算、个人主张的休息日/延时加班是否经过审批排班考勤印证且未安排调休、加班费计算基数。\n"
            "2. 补证复核与撤回口径：当卷内已补齐钉钉/门禁加班汇总及项目群周六/延时排班指令等第三方/工作场所文本证据时，"
            "必须调用 post_war_room(..., disagreement=false, addresses_message_ids=[...]) 明确撤回或限缩已闭合的质疑（部分月时效风险可限缩为方案风险提示）。\n"
            "3. 纯当事人自述且无新第三方证据时，绝对不得撤回质疑。完成后返回 JSON。"
        )
    if case_type == "general_labor":
        return (
            "先调用 list_challenges、list_facts 和 list_evidence 核对尚未撤回的质疑和全部证据（必要时可用 search_evidence）。"
            "提出 2-4 条聚焦核心法律要件与关键证据缺口的实质质疑（disagreement=true），并在补充可靠第三方/工作场所记录后撤回或限缩已闭合质疑。"
            "纯个人自述不得撤回任何实质质疑。完成后返回 JSON。"
        )
    return (
        "先调用 list_challenges、list_facts 和 list_evidence 核对尚未撤回的质疑和全部证据。\n"
        "1. 提出质疑（disagreement=true）应聚焦 2-4 条实质性核心抗辩："
        "缺失发薪月份（如 2026-06 记录缺失）、无考勤/打卡记录、无主管/店长排班或工作安排记录、转账备注服务费/劳务费与合同未约定固定月工资。"
        "不要把身份证复印件、工商登记信息、原件/盖章载体、微信原始截图核验、工资台账/社保个税由公司掌握等庭前或立案形式提示拆成十几条阻塞性 disagreement=true 质疑（如需提示可在一条 disagreement=false 的补充备忘中一并写明）。\n"
        "2. 补证复核与撤回口径：source_kind='user_upload' 仅表示上传渠道。当本案出现可靠的第三方或工作场所文本记录时"
        "（例如门店考勤导出含“签到/签退”、店长/主管工作群排班与请假指令、公司对公工资回单补齐缺失月份——即使使用同义词或不含扫描章图），"
        "必须调用 post_war_room(..., disagreement=false, addresses_message_ids=[...]) 逐一或批量传入 list_challenges 返回的完整消息 id，明确撤回或限缩已闭合的质疑；"
        "当对公工资回单+考勤记录+店长管理记录三者均已具备时，对“服务费/报酬约定”质疑也应限缩为“在案已有工资备注回单及考勤管理记录支撑劳动报酬初步主张，固定月薪数额与折算留待方案提示 [待核验]”并传入其 id 标为已回应。\n"
        "3. 若补件仅为无第三方来源的当事人自述（如“我自己写的说明”“当事人本人说明（未签字、无公章、无第三方来源）”），"
        "或未上传任何新的第三方证据，必须维持全部已有质疑，绝对不得撤回。完成后返回 JSON。"
    )


async def run_adversarial(ctx: RunContext) -> None:
    case_type = getattr(ctx.case, "case_type", "wage_arrears") or "wage_arrears"
    result = await run_model_loop(
        ctx,
        {
            "case_type": case_type,
            "instruction": _adversarial_instruction(case_type),
        },
    )
    ctx.set_output(result)
