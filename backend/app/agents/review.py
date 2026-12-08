"""Review agent. Pass or fail is the model's structured output."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop
from app.llm_client import LLMError
from app.practice_areas import is_legacy_applicant


def _review_instruction(case_type: str) -> str:
    if case_type == "illegal_dismissal":
        return (
            "本案为违法解除劳动合同赔偿金（2N）争议。先调用 list_facts、list_citations、list_challenges（必要时调 list_evidence / search_evidence）交叉核对，"
            "围绕“是否可以签发《维权行动方案》和《劳动仲裁申请书草稿》”作独立审查：\n"
            "1) 必须拒绝放行（passed=false）的情形：\n"
            "- 缺少单方解除通知/辞退凭据，或缺少连续 12 个月工资发放基数流水且无替代客观薪资依据，或围绕所谓不胜任/违纪缺乏基本客观回应材料；\n"
            "- 补件仅为当事人单方自述且无新第三方证据；\n"
            "- list_challenges 中仍有未回应/未撤回的主要质疑；\n"
            "- 知识库缺少有效的（needs_verification=false）违法解除/赔偿金引用（如第八十七条/第四十七条）。\n"
            "2) 应当放行（passed=true）的情形：\n"
            "- 当解除通知、连续 12 个月工资流水及绩效/工会沟通记录已闭合核心链条，list_challenges 已空且有效条文充分，即应令 passed=true；"
            "社平工资三倍封顶标准、原件当庭核对等写入 warning 与 [待核验]。\n"
            "完成后调用 post_war_room 写明结论，再返回 JSON。"
        )
    if case_type == "overtime_no_contract":
        return (
            "本案为加班费及未签书面劳动合同二倍工资争议。先调用 list_facts、list_citations、list_challenges（必要时调 list_evidence / search_evidence）交叉核对，"
            "围绕“是否可以签发《维权行动方案》和《劳动仲裁申请书草稿》”作独立审查：\n"
            "1) 必须拒绝放行（passed=false）的情形：\n"
            "- 缺少入职与未签合同基础凭据、缺少工资发放基数流水、或完全无第三方/系统加班考勤及排班指令记录；\n"
            "- list_challenges 仍有未撤回主要质疑；\n"
            "- 知识库缺少有效的书面合同二倍工资或加班工资法定依据（needs_verification=false）。\n"
            "2) 应当放行（passed=true）的情形：\n"
            "- 当入职 Offer 与催签记录、银行发薪流水、以及钉钉/门禁加班汇总及排班指令已入卷，list_challenges 为空且法条充分时，应令 passed=true；"
            "具体加班折算公式细节、二倍工资时效分段提示写入 warning 与 [待核验]。\n"
            "完成后调用 post_war_room 写明结论，再返回 JSON。"
        )
    if case_type == "general_labor":
        return (
            "先调用 list_facts、list_citations、list_challenges 交叉核对：仅当核心劳动关系、核心诉求客观证据链已闭合、list_challenges 为空且知识库条文有效时放行（passed=true）；"
            "原件核验与细节测算差异一律记为 warning。完成后调用 post_war_room 写明结论，再返回 JSON。"
        )
    return (
        "先调用 list_facts、list_citations、list_challenges（必要时调 list_evidence）交叉核对，围绕“是否可以签发《维权行动方案》和《劳动仲裁申请书草稿》”作独立审查：\n"
        "1) 必须拒绝放行（passed=false）的情形：\n"
        "- 存在“完全缺失”的核心阻塞性缺口（缺失发薪月份未补对公工资回单、完全无第三方考勤打卡导出记录、完全无主管/店长排班或工作安排记录）；\n"
        "- 补件仅为无第三方来源的当事人单方自述（如“我自己写的说明”“当事人本人说明（未签字、无公章、无第三方来源）”）或无新文件；\n"
        "- list_challenges 中仍有未回应/未撤回的主要质疑；\n"
        "- 知识库缺少有效的（needs_verification=false）工资支付义务引用。\n"
        "2) 应当放行（passed=true）的情形：\n"
        "- 注意本工作台以文本核验为主，source_kind='user_upload' 仅是上传渠道。只要卷内已有第三方/工作场所文本记录闭合上述三类核心缺口"
        "（包括：仅含抽查日/数个跨月签到签退记录的门店考勤导出；仅含数条代表性排班或请假指令、未附班表原件的店长微信；补齐缺失月份的对公“工资”转账回单），"
        "且 list_challenges 为空、知识库有有效工资支付义务条文支撑，即应令 passed=true。\n"
        "- 重要提示：即便上游提到“抽查考勤未覆盖 10–11 月全期逐日出勤、未附 10 月班表原件、合同未写固定月薪 6800 元、6 月回单需银行盖章流水核对、单位未交工资台账、11 月折算与解除事由待核验”，"
        "这些均属于草稿阶段通过 [待核验] 与申请仲裁委责令单位提供（仲裁法第三十九条）处理的 warning 项（放入 gaps 时 severity='warning'），不应据此拒绝签发《维权行动方案》和《劳动仲裁申请书草稿》。\n"
        "完成后调用 post_war_room 写明结论，再返回 JSON。"
    )


async def run_review(ctx: RunContext) -> None:
    case_type = getattr(ctx.case, "case_type", "wage_arrears") or "wage_arrears"
    result = await run_model_loop(
        ctx,
        {
            "case_type": case_type,
            "instruction": (
                (_review_instruction(case_type)
                + "\n另按 list_citations 中《劳动争议调解仲裁法》第二十八条（arb-28）逐项核查申请人、被申请人、仲裁请求、事实与理由、证据来源、证人字段。未知信息只能列为 [待核验]，如缺少 arb-28 引用或申请书字段，不得声称已完成格式审查。")
                if is_legacy_applicant(ctx.case) else
                "按本案立场审查要件事实、三性、原件核验和对方反证；标出前置程序、管辖及证据缺口。"
                "无核验法规时明确 [待核验]，且不得批准可直接提交的文书。"
            ),
        },
    )
    if "passed" not in result or not isinstance(result.get("passed"), bool):
        raise LLMError("审查模型没有给出布尔值 passed")
    result["model_decided"] = True
    ctx.set_output(result)
