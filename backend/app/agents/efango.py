"""Supervisor. Legal conclusions still come from the specialist models."""

from __future__ import annotations

import json

from sqlmodel import select

from app.agents.base import RunContext, _record_model_stop
from app.agents.loop import run_model_loop
from app.clock import now_iso
from app.llm_client import LLMError
from app.models import AgentTask, Evidence, LegalCitation
from app.services.delivery import DeliveryBlocked, accept_model_deliverables
from app.services.intake import schedule_first_wave
from app.services.strategy import propose_candidate
from app.services.tasks import add_task, latest_task
from app.services.waiting import begin_waiting_wave


async def run_efango(ctx: RunContext) -> None:
    kind = ctx.task.task_kind
    if kind == "efango_intake":
        await _intake(ctx)
    elif kind == "efango_gate":
        await _gate(ctx)
    elif kind == "efango_close":
        await _close_for_user(ctx)
    else:
        await _reply(ctx)


async def _intake(ctx: RunContext) -> None:
    rows = ctx.session.exec(select(Evidence).where(Evidence.case_id == ctx.case.id)).all()
    evidence_files = [
        {"id": row.id, "filename": row.filename, "source_kind": row.source_kind}
        for row in rows
    ]
    result = await run_model_loop(
        ctx,
        {
            "instruction": (
                "完成新案建档并启动首轮流水线：先调用 set_case_status(status='analyzing', lifecycle_stage='研究与证据分析')、"
                "notify_user 告知当事人团队已开工、post_war_room 记录分工，再调用 dispatch_pipeline(wave='first')。"
                "随后立即返回 JSON：{\"next_task\": \"<dispatch_pipeline返回的next_task>\", \"start_team\": true}。"
                "建档阶段不要自己写事实节点、不要创建专员、不要创建待办。"
            ),
            "evidence_files": evidence_files,
        },
    )
    if not isinstance(result, dict) or not result.get("next_task"):
        raise LLMError("建档模型没有给出 next_task")
    if result.get("start_team") is True:
        fact_id = schedule_first_wave(ctx.session, ctx.case.id, after_task_id=ctx.task.id)
        existing = ctx.session.get(AgentTask, str(result["next_task"]))
        if existing is None or existing.case_id != ctx.case.id:
            result["next_task"] = fact_id
    ctx.set_output(result)


async def _gate(ctx: RunContext) -> None:
    from app.practice_areas import is_legacy_applicant

    if not is_legacy_applicant(ctx.case):
        await _litigation_gate(ctx)
        return
    review = latest_task(ctx.session, ctx.case.id, ["review"])
    review_payload: dict = {}
    if review and review.output_ref:
        try:
            review_payload = json.loads(review.output_ref)
        except json.JSONDecodeError:
            review_payload = {}
    model_passed = review_payload.get("passed") is True and review_payload.get("model_decided") is True
    saved_articles: list[str] = []
    case_type = getattr(ctx.case, "case_type", "wage_arrears") or "wage_arrears"
    if model_passed:
        citations = ctx.session.exec(
            select(LegalCitation).where(LegalCitation.case_id == ctx.case.id)
        ).all()
        saved_articles = sorted({row.article_no for row in citations if row.source != "kb_miss"})
        if case_type == "wage_arrears":
            statute_focus = "（至少涵盖工资支付义务如第五十条/第三十条/第七条、仲裁时效第二十七条、管辖第二十一条）"
            unverified_hint = "（如固定月薪基数按惯例/同工同酬主张、11 月日工资折算标准、停工解除事由等）"
        elif case_type == "illegal_dismissal":
            statute_focus = "（涵盖解除事由与工会程序如第四十条/第四十三条、违法解除赔偿金与年限基数如第四十八条/第八十七条/第四十七条、仲裁时效第二十七条与管辖第二十一条）"
            unverified_hint = "（如社平工资三倍封顶核实、未休年假或具体交接原件核对等）"
        elif case_type == "overtime_no_contract":
            statute_focus = "（涵盖未签书面合同二倍工资第八十二条、工时与加班工资第四十四条/第十三条、仲裁时效第二十七条与举证责任第三十九条）"
            unverified_hint = "（如部分早期月份二倍工资时效边界、具体逐时考勤核对等）"
        else:
            statute_focus = "（涵盖本案核心实体条款及仲裁时效第二十七条、管辖第二十一条）"
            unverified_hint = "（如具体折算口径、未附原件细节等）"
        instruction = (
            "独立审查已经通过（review_passed=true）。请先调用 list_facts、list_citations、list_evidence 核对全部事实编号、"
            "知识库原文和证据清单，然后只在最终 JSON 的 plan_markdown 和 application_markdown 字段同时输出两份完整 Markdown 交付件。\n"
            "硬性要求：\n"
            "1. 两份文件的第一行首字必须严格为「AI 法律辅助参考，正式提交前建议由执业律师复核」（前面不要加 >、#、** 或空格），"
            "最后一行末字必须严格为「AI 法律辅助参考，正式提交前建议由执业律师复核」（末尾不要加句号「。」或其他标点）。\n"
            f"2. 两份文书都要设置「规范依据」或「规范引用」章节，原样引用 list_citations 中的条文原文{statute_focus}。\n"
            "3. 文中只能出现 saved_citation_articles / list_citations 返回的法条编号（如“第五十条”“第二十七条”），严禁自创任何未在列表中的“第X条”；"
            "分条列项请用“1. 2. 3.”或“第一项/第二项”，绝对不要用“第一条、第二条、第三条”当作序号，否则门禁会把序号判成未收录法条而拦截。\n"
            f"4. 知识库没有明确记载或事实尚待确认的数额/细节{unverified_hint}，必须写明 [待核验]；并将 review.gaps 中的 warning 项（原件核对、向仲裁委申请责令单位提供单位掌握材料、立案准备身份证与工商登记信息）写入方案风险提示与后续步骤。\n"
            "5. 仲裁申请书依照《劳动争议调解仲裁法》第二十八条逐项列出申请人姓名、性别、年龄、职业、工作单位、住所、通讯地址、联系电话；被申请人名称、住所、法定代表人或主要负责人姓名及职务；仲裁请求、事实与理由、证据和证据来源、证人姓名和住所（无证人时明确写无）。未知字段写 [待核验]，严禁虚构姓名、性别、出生日期、单位住所、法定代表人、负责人、证人或证据。工作地点不能代替单位住所。\n"
            "6. 两份文书各自控制在 800-1300 字，结构清晰并保留核心法条原文引用，避免超长截断。"
        )
    else:
        instruction = (
            "独立审查尚未放行（review_passed=false）。不要撰写交付件（plan_markdown 与 application_markdown 必须为空字符串），"
            "不要直接把案件状态设为 waiting_user，也不要在这里创建待办。\n"
            "如因劳动关系履行证据不足等确需增补本案专员，才调用 spawn_agent 后再用其返回的精确 slug 调用 dispatch_task(..., task_kind='specialist_work')，"
            "并在 specialist_task 中填入返回的任务 id；如不需要增补专员，直接将 specialist_task 设为 null。\n"
            "返回 JSON：{\"passed\": false, \"needs_user\": true, \"specialist_task\": null, \"plan_markdown\": \"\", \"application_markdown\": \"\"}。"
        )
    gate_payload: dict = {
        "case_type": case_type,
        "instruction": instruction,
        "review_passed": model_passed,
        "review": review_payload,
    }
    if model_passed:
        gate_payload["saved_citation_articles"] = saved_articles
    result = await run_model_loop(ctx, gate_payload)
    if model_passed:
        if not result.get("plan_markdown") or not result.get("application_markdown"):
            reason = "审查已通过，但门禁模型未同时产出维权行动方案和仲裁申请书草稿"
            _record_model_stop(ctx.session, ctx.case, ctx.definition.slug, ctx.task.task_kind, reason)
            raise LLMError(reason)
        try:
            documents = accept_model_deliverables(
                ctx.session,
                ctx.case.id,
                result["plan_markdown"],
                result["application_markdown"],
            )
        except DeliveryBlocked as exc:
            ctx.tools.call("post_war_room", body=f"终稿被门禁拦住：{exc}")
            reason = f"终稿未通过核验门禁：{exc}"
            _record_model_stop(ctx.session, ctx.case, ctx.definition.slug, ctx.task.task_kind, reason)
            raise LLMError(reason) from exc
        ctx.case.plan_markdown = documents["plan_markdown"]
        ctx.case.application_markdown = documents["application_markdown"]
        ctx.case.status = "approved"
        ctx.case.lifecycle_stage = "方案与执行"
        ctx.case.updated_at = now_iso()
        ctx.session.add(ctx.case)
        ctx.session.commit()
        propose_candidate(ctx.session, ctx.case.id)
        ctx.tools.call("set_case_status", status="approved", lifecycle_stage="方案与执行")
        ctx.tools.call(
            "notify_user",
            body=(
                "独立审查已经通过。维权行动方案和劳动仲裁申请书草稿可以在「案卷与交付物」查看、导出。"
                "两份文件都带有知识库条文原文。AI 法律辅助参考，正式提交前建议由执业律师复核。"
            ),
            dedupe_key=f"deliverables-ready:{ctx.case.id}",
        )
        result["passed"] = True
        ctx.set_output(result)
        return
    specialist = result.get("specialist_task")
    dep_task = None
    if isinstance(specialist, str) and specialist.strip():
        candidate = ctx.session.get(AgentTask, specialist.strip())
        if (
            candidate is not None
            and candidate.case_id == ctx.case.id
            and candidate.status in {"queued", "running", "waiting_dep"}
        ):
            dep_task = candidate
    close = add_task(
        ctx.session,
        case_id=ctx.case.id,
        agent_id="efango",
        task_kind="efango_close",
        depends_on=[dep_task.id] if dep_task else [ctx.task.id],
        status="waiting_dep",
        expected_output="创建待办并把案件挂起。",
        context_task_ids=[review.id] if review else [],
    )
    result["passed"] = False
    result["specialist_task"] = dep_task.id if dep_task else None
    result["close_task"] = close.id
    ctx.set_output(result)


async def _close_for_user(ctx: RunContext) -> None:
    review = latest_task(ctx.session, ctx.case.id, ["review"])
    review_payload: dict = {}
    if review and review.output_ref:
        try:
            review_payload = json.loads(review.output_ref)
        except json.JSONDecodeError:
            review_payload = {}
    result = await run_model_loop(
        ctx,
        {
            "instruction": (
                "把 review.gaps 中的阻塞性缺口合并为 2-4 条简洁、可执行的当事人待办并调用 create_action_item：\n"
                "- 每条待办必须给出不同的短编码 action_kind（如 missing_pay_record、no_attendance、no_management、answer_challenges），"
                "绝对不要在 action_kind 中填 'file'/'text'/'confirm'（那是 required_kind）；\n"
                "- 若 review.gaps 为空但未放行，创建 1 条 action_kind='answer_challenges' 的待办。\n"
                "最多发 1 条简短讨论室记录，不要重复调用相同 action_kind。创建完后立即调用 submit_result 或返回 JSON：{\"actions\": [\"待办id或标题\"]}。"
            ),
            "review": review_payload,
        },
    )
    if "actions" not in result:
        result["actions"] = []
    begin_waiting_wave(ctx.session, ctx.case)
    ctx.session.refresh(ctx.case)
    ctx.set_output(result)


async def _reply(ctx: RunContext) -> None:
    result = await run_model_loop(ctx, {"question": ctx.task.input_ref})
    if not result.get("replied"):
        result["replied"] = True
    ctx.set_output(result)


async def _litigation_gate(ctx: RunContext) -> None:
    from app.practice_areas import documents_for_case
    from app.message_bus import notify_user
    from app.services.artifact_versions import ArtifactServiceError, ensure_current_version, save_manual_version
    from app.services.delivery import build_litigation_draft

    review = latest_task(ctx.session, ctx.case.id, ["review"])
    result = json.loads(review.output_ref) if review and review.output_ref else {}
    model_passed = result.get("passed") is True and result.get("model_decided") is True
    created = []
    existing_draft = False
    if model_passed:
        kind = documents_for_case(ctx.case)[0]
        try:
            ensure_current_version(ctx.session, ctx.case, kind)
            existing_draft = True
        except ArtifactServiceError as exc:
            if exc.status_code != 404:
                raise
            content = build_litigation_draft(ctx.session, ctx.case, kind)
            draft = save_manual_version(ctx.session, ctx.case, kind, base_version_id=None,
                                        content=content, source="dossier_draft", commit=False)
            created.append(draft["current"]["id"])
    ctx.case.status = "waiting_user"
    ctx.case.lifecycle_stage = "待人工核验"
    ctx.session.add(ctx.case)
    ctx.set_output({"passed": False, "review_model_passed": model_passed,
                    "draft_artifact_ids": created, "existing_draft": existing_draft, "needs_user": True})
    message = (
        "本轮分析已完成，请查看已有草稿与本轮材料，按需生成新版本并核验法律依据。"
        if existing_draft else
        "本轮分析已完成，请查看待核验事项和可用草稿，补充材料或联系律师复核。"
    )
    notify_user(ctx.session, ctx.case.id, message, dedupe_key=f"matter-review:{ctx.task.id}")
