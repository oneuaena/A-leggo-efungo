"""Research agent. Citations are saved only when the model calls save_citation."""

from __future__ import annotations

from app.agents.base import RunContext
from app.agents.loop import run_model_loop
from app.law_kb import has_verified_kb
from app.practice_areas import area_for_case, is_legacy_applicant


def _scope_instruction(region_code: str | None) -> str:
    code = (region_code or "UNSET").upper()
    notes = {
        "UNSET": "案件地点未设置：目前只检索全国法，先提示用户补充劳动合同履行地并核验地方规则。",
        "CN": "当前仅检索全国法；若实际履行地涉及地方规则，提示补充具体地点。",
        "GD": "检索全国法和已核对的广东省条文；地方覆盖不完整，深圳案件需改选深圳并检索深圳条文。",
        "440300": "检索全国、广东和已核对的深圳条文；知识库只覆盖明确列出的条款，适用冲突交由人工审查。",
        "330100": "当前只检索全国法；杭州地方规则未进入已核验检索集，须标注待人工核验。",
        "310000": "当前只检索全国法；上海地方规则未进入已核验检索集，须标注待人工核验。",
    }
    return (
        f"\n本案案件地点代码为 {code}。{notes.get(code, notes['UNSET'])} "
        "仅引用工具实际返回的条文；留意每条的 jurisdiction、适用门槛、版本/生效日期和 needs_verification。"
        "工资支付暂行规定效力待人工复核，不得作为现行依据；遇到地域冲突、履行地不明或规则未覆盖，调用 record_unverified。"
    )


def _research_instruction(case_type: str, region_code: str | None = "UNSET") -> str:
    if case_type == "illegal_dismissal":
        return (
            "本案为违法解除劳动合同赔偿金（2N）争议。使用 search_statutes 从本地知识库精准检索并保存本案最核心的 8 到 12 条直接相关条文：\n"
            "重点覆盖：过失性/无过失性辞退条件（lcl-39 / lcl-40）、禁止解除情形与通知工会程序（lcl-42 / lcl-43）、"
            "违法解除继续履行或支付赔偿金（lcl-48 / lcl-87）、经济补偿与赔偿金计算年限/月工资基数（lcl-47 / lcl-97）、"
            "离职工资结清与无固定期限合同提示（lcl-50 / lcl-14）、仲裁申请书法定字段（arb-28）、以及仲裁管辖、时效与用人单位举证责任（arb-21 / arb-27 / arb-39）。\n"
            "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
            "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
            + _scope_instruction(region_code)
        )
    if case_type == "overtime_no_contract":
        return (
            "本案为加班费及未签书面劳动合同二倍工资争议。使用 search_statutes 从本地知识库精准检索并保存本案最核心的 8 到 12 条直接相关条文：\n"
            "重点覆盖：应当订立书面合同与二倍工资责任（lcl-10 / lcl-82 / lcl-14）、加班工时上限与休假原则（labor-law-36 / labor-law-38 / labor-law-41）、"
            "延长工作时间及休息日/法定休假日加班费标准（labor-law-44 / lcl-31 / wage-13）、"
            "工资支付与约定不明处理（lcl-30 / lcl-18 / wage-6）、仲裁申请书法定字段（arb-28）、以及仲裁时效、管辖与举证责任（arb-21 / arb-27 / arb-39）。\n"
            "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
            "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
            + _scope_instruction(region_code)
        )
    if case_type == "general_labor":
        return (
            "使用 search_statutes 从本地劳动法律法规知识库精准检索并保存本案最直接相关的 8 到 12 条条文，"
            "涵盖实体权利依据、程序管辖（arb-21）、仲裁时效（arb-27）、仲裁申请书法定字段（arb-28）及举证责任（arb-39）。\n"
            "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
            "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
            + _scope_instruction(region_code)
        )
    return (
        "使用 search_statutes 从本案地域适用范围内的全国劳动法律规范及已核对的地方工资支付条文"
        "精准检索并只保存本案最核心的 8 到 12 条直接相关条文（避免全库 32 条全部保存）：\n"
        "必选范围包括：工资支付义务与及时足额支付（如 labor-law-50 / lcl-30 / wage-6 / wage-7 / wage-9）、"
        "报酬约定不明处理（lcl-18 / lcl-11）、解除与经济补偿参考（lcl-38 / lcl-46）、"
        "仲裁管辖与一年时效（arb-21 / arb-27）、仲裁申请书法定字段（arb-28）、用人单位举证责任（arb-39），以及若有书面合同时提示 lcl-82 不直接主张二倍工资。\n"
        "请在 1-2 轮 search_statutes + 1 轮 save_citation 内完成；conclusion 不超过 40 字且不粘贴条文全文。"
        "检索不到再调用 record_unverified 并写 [待核验]。完成后发一条讨论室消息并返回 JSON。"
        + _scope_instruction(region_code)
    )


async def run_research(ctx: RunContext) -> None:
    case_type = getattr(ctx.case, "case_type", "wage_arrears") or "wage_arrears"
    area = area_for_case(ctx.case)
    if not has_verified_kb(area.slug):
        ctx.set_output({"sources": [], "reason": "no_knowledge_base", "detail": "法律依据 [待核验]"})
        return
    result = await run_model_loop(
        ctx,
        {
            "case_type": case_type,
            "instruction": (
                _research_instruction(case_type, getattr(ctx.case, "region_code", "UNSET"))
                if is_legacy_applicant(ctx.case) else
                "按我方立场和要件检索本领域已核验法规；只保存来源和原文可核对的条文。"
            ),
        },
    )
    ctx.set_output(result)
