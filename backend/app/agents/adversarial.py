"""Adversarial agent. Challenges are the model's tool calls, not a local checklist."""

from __future__ import annotations

from app.agents.base import RunContext
from app.practice_areas import is_legacy_applicant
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
            "instruction": (_adversarial_instruction(case_type) if is_legacy_applicant(ctx.case) else
                "按我方立场梳理对方主张、反证及可能回应；逐项核对证明目的、三性、原件和举证责任。"),
        },
    )
    ctx.set_output(result)


async def run_opponent_round(ctx: RunContext) -> None:
    """Append a separate round with quoted opponent material and draft versions."""
    import json

    from pydantic import BaseModel, Field, ValidationError

    from app.agents.base import practice_context
    from app.agents.loop import parse_json_object
    from app.config import llm_call_params
    from app.llm_client import LLMClient, LLMError
    from app.models import Evidence
    from app.practice_areas import documents_for_case
    from app.services.artifact_versions import ArtifactServiceError, ensure_current_version, save_manual_version
    from app.services.delivery import build_litigation_draft
    from app.services.litigation import legal_elements
    from app.services.untrusted import POLICY, wrap_untrusted

    class Issue(BaseModel):
        quote: str = Field(min_length=1, max_length=800)
        issue: str = Field(min_length=1, max_length=500)
        response: str = Field(min_length=1, max_length=1000)

    class Result(BaseModel):
        issues: list[Issue] = Field(min_length=1, max_length=12)

    evidence = ctx.session.get(Evidence, ctx.task.input_ref)
    if evidence is None or evidence.case_id != ctx.case.id or not evidence.raw_text.strip():
        raise LLMError("需要可检索的本案对方材料")
    transcript = evidence.raw_text[:18000]
    context = {"document_role": evidence.document_role, "probative_review": evidence.probative_review,
               "elements": [item.model_dump() for item in legal_elements(ctx.session, ctx.case.id)[:15]]}
    params = llm_call_params("adversarial")
    turn = await LLMClient().complete_with_tools(
        [
            {"role": "system", "content": practice_context(ctx.case) + "\n" + POLICY +
             "\n逐项分析对方文书。每项仅输出 quote（材料中逐字原文）、issue（争点）、response（拟回应）。"
             "回应须标明不确定信息，无依据不得填充，不得引用法条编号。返回 JSON 对象 {issues:[...]}。"},
            {"role": "user", "content": wrap_untrusted(transcript, "opponent document") + "\n" +
             wrap_untrusted(json.dumps(context, ensure_ascii=False)[:5000], "case analysis data")},
        ],
        temperature=params["temperature"], max_tokens=3000, model=params["model"],
        response_format={"type": "json_object"},
    )
    try:
        result = Result.model_validate(parse_json_object(turn.content or ""))
    except (ValidationError, ValueError) as exc:
        raise LLMError("对抗轮次未返回合格的逐项分析") from exc
    if any(item.quote not in transcript for item in result.issues):
        raise LLMError("对抗轮次的引文无法在原材料核对")
    ctx.session.refresh(ctx.task)
    ctx.session.refresh(ctx.case)
    if ctx.task.status != "running" or ctx.case.status == "deleting":
        return

    response = "；".join(f"{index}. {item.issue}：{item.response}" for index, item in enumerate(result.issues, 1))
    candidates = {"defense_statement": "逐条回应", "evidence_cross_exam": "证明目的回应"}
    if evidence.document_role == "first_instance_judgment":
        candidates["appeal_points"] = "逐项回应"
    artifacts = []
    for kind, heading in candidates.items():
        if kind not in documents_for_case(ctx.case):
            continue
        try:
            prior = ensure_current_version(ctx.session, ctx.case, kind)
        except ArtifactServiceError as exc:
            if exc.status_code != 404:
                raise
            prior = None
        content = build_litigation_draft(ctx.session, ctx.case, kind, round_sections={heading: response})
        import hashlib

        if prior and prior.content_hash == hashlib.sha256(content.encode()).hexdigest():
            continue
        draft = save_manual_version(ctx.session, ctx.case, kind, base_version_id=prior.id if prior else None,
                                    content=content, source="opponent_round", commit=False)
        artifacts.append(draft["current"]["id"])
    ctx.set_output({"issues": [item.model_dump() for item in result.issues], "artifacts": artifacts})
