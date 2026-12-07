"""Research agent. Citations are saved only when the model calls save_citation."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop


def _research_instruction(case_type: str) -> str:
    if case_type == "illegal_dismissal":
        return (
            "本案为违法解除劳动合同赔偿金（2N）争议。使用 search_statutes 从本地知识库精准检索并保存本案最核心的 8 到 12 条直接相关条文：\n"
            "重点覆盖：过失性/无过失性辞退条件（lcl-39 / lcl-40）、禁止解除情形与通知工会程序（lcl-42 / lcl-43）、"
            "违法解除继续履行或支付赔偿金（lcl-48 / lcl-87）、经济补偿与赔偿金计算年限/月工资基数（lcl-47 / lcl-97）、"
            "离职工资结清与无固定期限合同提示（lcl-50 / lcl-14）、仲裁申请书法定字段（arb-28）、以及仲裁管辖、时效与用人单位举证责任（arb-21 / arb-27 / arb-39）。\n"
            "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
            "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
        )
    if case_type == "overtime_no_contract":
        return (
            "本案为加班费及未签书面劳动合同二倍工资争议。使用 search_statutes 从本地知识库精准检索并保存本案最核心的 8 到 12 条直接相关条文：\n"
            "重点覆盖：应当订立书面合同与二倍工资责任（lcl-10 / lcl-82 / lcl-14）、加班工时上限与休假原则（labor-law-36 / labor-law-38 / labor-law-41）、"
            "延长工作时间及休息日/法定休假日加班费标准（labor-law-44 / lcl-31 / wage-13）、"
            "工资支付与约定不明处理（lcl-30 / lcl-18 / wage-6）、仲裁申请书法定字段（arb-28）、以及仲裁时效、管辖与举证责任（arb-21 / arb-27 / arb-39）。\n"
            "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
            "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
        )
    if case_type == "general_labor":
        return (
            "使用 search_statutes 从本地劳动法律法规知识库精准检索并保存本案最直接相关的 8 到 12 条条文，"
            "涵盖实体权利依据、程序管辖（arb-21）、仲裁时效（arb-27）、仲裁申请书法定字段（arb-28）及举证责任（arb-39）。\n"
            "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
            "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
        )
    return (
        "使用 search_statutes 从本地四部劳动规范（劳动法、劳动合同法、工资支付暂行规定、劳动争议调解仲裁法）"
        "精准检索并只保存本案最核心的 8 到 12 条直接相关条文（避免全库 32 条全部保存）：\n"
        "必选范围包括：工资支付义务与及时足额支付（如 labor-law-50 / lcl-30 / wage-6 / wage-7 / wage-9）、"
        "报酬约定不明处理（lcl-18 / lcl-11）、解除与经济补偿参考（lcl-38 / lcl-46）、"
        "仲裁管辖与一年时效（arb-21 / arb-27）、仲裁申请书法定字段（arb-28）、用人单位举证责任（arb-39），以及若有书面合同时提示 lcl-82 不直接主张二倍工资。\n"
        "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
        "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
    )


async def run_research(ctx: RunContext) -> None:
    case_type = getattr(ctx.case, "case_type", "wage_arrears") or "wage_arrears"
    result = await run_model_loop(
        ctx,
        {
            "case_type": case_type,
            "instruction": _research_instruction(case_type),
        },
    )
    ctx.set_output(result)
