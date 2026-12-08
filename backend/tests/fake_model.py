"""Test double that reads the prompt and returns tool calls. Not used in production."""

from __future__ import annotations

import json
import os
import re

from app.llm_client import LLMTurn, ToolCall
from app.services.untrusted import BEGIN, END

DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核"


def respond(messages: list[dict], tools: list[dict] | None = None) -> LLMTurn:
    del tools
    kind = _task_kind(messages)
    called = _called(messages)
    payloads = _payloads(messages)
    blob = _blob(messages)
    if kind == "efango_intake":
        return _intake(called, payloads)
    if kind == "fact_sorting":
        return _facts(called, payloads)
    if kind == "evidence_analysis":
        return _gaps(called, payloads, blob)
    if kind == "legal_research":
        return _research(called, payloads)
    if kind == "adversarial":
        return _adversarial(called, payloads, blob)
    if kind == "review":
        return _review(called, payloads, blob)
    if kind == "specialist_work":
        return _specialist(called, payloads, blob)
    if kind == "efango_gate":
        return _gate(called, payloads, blob)
    if kind == "efango_close":
        return _close(called, payloads, blob)
    if kind.endswith("user_reply"):
        if "reply_user" not in called:
            return _calls([("reply_user", {"body": "按已经入库的案卷回答，不新增法条。"})])
        return _final({"replied": True, "answer": "按已经入库的案卷回答，不新增法条。"})
    return _final({"ok": True})


def _intake(called: list[str], payloads: list[dict]) -> LLMTurn:
    if "dispatch_pipeline" not in called:
        return _calls(
            [
                ("set_case_status", {"status": "analyzing", "lifecycle_stage": "研究与证据分析", "summary": "欠薪争议，先核对证据。"}),
                (
                    "notify_user",
                    {
                        "body": "委托材料已经建档，团队开始工作。接下来会做事实拆分、法规检索、对方立场的质疑和独立审查。如果关键证据还缺，我会停下来告诉你要补什么。",
                        "dedupe_key": "team-started",
                    },
                ),
                ("post_war_room", {"body": "已建档。顺序是：事实拆分、证据缺口、法规检索、对抗质疑、独立审查。"}),
                ("dispatch_pipeline", {"wave": "first"}),
            ]
        )
    next_task = "scheduled"
    for item in payloads:
        if item.get("next_task"):
            next_task = item["next_task"]
    return _final({"next_task": next_task, "start_team": True})


def _facts(called: list[str], payloads: list[dict]) -> LLMTurn:
    if "list_evidence" not in called:
        return _calls([("list_evidence", {})])
    if "search_evidence" not in called:
        return _calls(
            [
                ("search_evidence", {"query": query, "limit": 8})
                for query in ("甲方", "主张月工资", "服务费", "考勤", "主管")
            ]
        )
    if "write_fact_node" not in called and "post_war_room" not in called:
        items = []
        for payload in payloads:
            items.extend(payload.get("items") or [])
            for hit in payload.get("hits") or []:
                if isinstance(hit, dict):
                    items.append(
                        {
                            "id": hit.get("evidence_id"),
                            "filename": hit.get("filename") or "",
                            "raw_text": hit.get("snippet") or "",
                        }
                    )
        unique = {}
        for item in items:
            if item.get("id"):
                existing = unique.setdefault(item["id"], {**item, "raw_text": ""})
                if item.get("raw_text"):
                    existing["raw_text"] += "\n" + item["raw_text"]
                if not existing.get("filename"):
                    existing["filename"] = item.get("filename") or ""
        items = list(unique.values())
        items = [item for item in items if not _is_self_note(item.get("filename") or "", item.get("raw_text") or "")]
        blob = "\n".join(item.get("raw_text") or "" for item in items)
        calls: list[tuple[str, dict]] = []
        contract_ids = [item["id"] for item in items if "劳动合同" in (item.get("filename") or "") or "甲方" in (item.get("raw_text") or "")]
        claim_ids = [item["id"] for item in items if "主张月工资" in (item.get("raw_text") or "")]
        if "甲方" in blob:
            calls.append(("write_fact_node", {"kind": "confirmed_fact", "content": "书面材料载明双方签有协议，岗位、工时和劳动报酬约定较为概括。", "evidence_ids": contract_ids[:1]}))
        for item in items:
            for match in re.finditer(r"转账日期：(\d{4}-\d{2}-\d{2})；对应月份：(\d{4}-\d{2})；金额：(\d+)元；备注：([^；\n]+)", item.get("raw_text") or ""):
                calls.append(
                    (
                        "write_fact_node",
                        {
                            "kind": "confirmed_fact",
                            "content": f"{match.group(1)} 转账 {match.group(3)} 元，对应 {match.group(2)}，备注「{match.group(4)}」。",
                            "evidence_ids": [item["id"]],
                            "event_time": match.group(1),
                        },
                    )
                )
        if "主张月工资" in blob:
            calls.append(("write_fact_node", {"kind": "user_claim", "content": "劳动者主张月工资及欠付月份，并称因报酬未付而停止提供劳动。", "evidence_ids": claim_ids[:1]}))
        if _has_attendance(blob):
            ids = [item["id"] for item in items if _has_attendance(item.get("raw_text") or "")]
            calls.append(("write_fact_node", {"kind": "confirmed_fact", "content": "第三方考勤材料载明了签到或上班打卡时间。", "evidence_ids": ids[:1]}))
        if _has_management(blob):
            ids = [item["id"] for item in items if _has_management(item.get("raw_text") or "")]
            calls.append(("write_fact_node", {"kind": "confirmed_fact", "content": "主管或店长在记录中安排了开店、班表或日常工作。", "evidence_ids": ids[:1]}))
        if ("服务费" in blob or "劳务费" in blob) and not _has_attendance(blob):
            calls.append(("write_fact_node", {"kind": "unverified_inference", "content": "部分转账备注为服务费或劳务费，在补强考勤和管理记录前不能直接认定为工资。", "evidence_ids": contract_ids[:1]}))
        calls.append(("post_war_room", {"body": f"事实拆分完成，本轮准备写入 {len(calls) - 1} 条事实节点。"}))
        return _calls(calls or [("post_war_room", {"body": "材料里没有可拆分的事实。"})])
    written = [item for item in payloads if item.get("kind")]
    counts: dict[str, int] = {}
    for item in written:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return _final({"written": len(written), "counts": counts})


def _gaps(called: list[str], payloads: list[dict], blob: str) -> LLMTurn:
    if "search_evidence" not in called:
        return _calls(
            [
                ("search_evidence", {"query": query, "limit": 8})
                for query in ("上班打卡", "签到", "按我排班", "补发2026年6月工资")
            ]
        )
    searched = []
    for payload in payloads:
        for hit in payload.get("hits") or []:
            if isinstance(hit, dict) and not _is_self_note(hit.get("filename") or "", hit.get("snippet") or ""):
                searched.append(hit.get("snippet") or "")
    gaps = _gap_list(blob, "\n".join(searched))
    if "post_war_room" not in called:
        detail = "；".join(item["detail"] for item in gaps) or "没有新的阻塞性缺口。"
        return _calls([("post_war_room", {"body": "证据分析：" + detail})])
    return _final({"gaps": gaps})


def _research(called: list[str], payloads: list[dict]) -> LLMTurn:
    if "search_statutes" not in called:
        return _calls(
            [
                ("search_statutes", {"article": "第五十条", "statute": "劳动法", "limit": 1}),
                ("search_statutes", {"article": "第三十条", "statute": "劳动合同法", "limit": 1}),
                ("search_statutes", {"article": "第七条", "statute": "劳动合同法", "limit": 1}),
                ("search_statutes", {"article": "第十八条", "statute": "劳动合同法", "limit": 1}),
                ("search_statutes", {"article": "第八十二条", "statute": "劳动合同法", "limit": 1}),
                ("search_statutes", {"article": "第二十七条", "statute": "劳动争议调解仲裁法", "limit": 1}),
                ("search_statutes", {"article": "第二十一条", "statute": "劳动争议调解仲裁法", "limit": 1}),
                ("search_statutes", {"article": "第二十八条", "statute": "劳动争议调解仲裁法", "limit": 1}),
                ("search_statutes", {"article": "第七条", "statute": "工资支付暂行规定", "limit": 1}),
            ]
        )
    if "save_citation" not in called:
        articles = []
        seen: set[str] = set()
        for payload in payloads:
            for article in payload.get("articles") or []:
                if article["id"] in seen:
                    continue
                seen.add(article["id"])
                articles.append(article)
        calls = []
        for article in articles:
            needs = bool(article.get("needs_verification")) or not article.get("source_url")
            conclusion = f"检索到《{article['statute']}》{article['article']}。"
            if needs:
                conclusion = "[待核验] " + conclusion
            calls.append(("save_citation", {"kb_id": article["id"], "conclusion": conclusion, "needs_verification": needs}))
        calls.append(("post_war_room", {"body": "法规检索完成，只写入检索命中的知识库编号。"}))
        return _calls(calls)
    sources = [item.get("source") for item in payloads if item.get("source")]
    return _final({"sources": sources})


def _adversarial(called: list[str], payloads: list[dict], blob: str) -> LLMTurn:
    if "list_challenges" not in called:
        return _calls([("list_challenges", {})])
    gaps = _structured_gaps(blob) or _gap_list(blob)
    blocking = [item for item in gaps if item.get("severity") == "blocking"]
    open_items = _challenge_items(payloads)
    if "post_war_room" not in called:
        posts: list[tuple[str, dict]] = []
        if blocking:
            for gap in blocking:
                tag = {
                    "missing_pay_record": "missing_month_record",
                    "no_attendance": "no_attendance_no_management",
                    "no_management": "no_attendance_no_management",
                }.get(gap["code"], gap["code"])
                posts.append(("post_war_room", {"body": "对方可能主张：" + gap["detail"], "disagreement": True, "disagreement_tag": tag}))
            if any("服务费" in blob or "劳务费" in blob for _ in [0]) and "上班打卡" not in blob:
                posts.append(("post_war_room", {"body": "对方可能主张转账备注是服务费或劳务费，不是工资。", "disagreement": True, "disagreement_tag": "service_fee_not_wage"}))
        else:
            for item in open_items:
                if item.get("id"):
                    posts.append(
                        (
                            "post_war_room",
                            {
                                "body": f"补证之后不再坚持质疑（{item.get('disagreement_tag')}）。",
                                "disagreement": False,
                                "addresses_message_id": item["id"],
                            },
                        )
                    )
        if not posts:
            posts.append(("post_war_room", {"body": "本轮没有新的主要质疑。"}))
        return _calls(posts)
    raised = len(blocking)
    return _final({"raised": raised, "addressed": 0 if blocking else len(open_items), "desired": [item["code"] for item in blocking]})


def _review(called: list[str], payloads: list[dict], blob: str) -> LLMTurn:
    if "list_challenges" not in called:
        return _calls([("list_challenges", {}), ("list_citations", {})])
    gaps = _structured_gaps(blob) or _gap_list(blob)
    blocking = [item for item in gaps if item.get("severity") == "blocking"]
    open_items = _challenge_items(payloads)
    forced = os.environ.get("FORCE_REVIEW_FAIL") == "1"
    passed = not forced and not blocking and not open_items
    reasons = []
    if forced:
        reasons.append("测试要求审查模型本次不通过。")
    if blocking:
        reasons.append("模型看到的证据缺口：" + "；".join(item["detail"] for item in blocking))
    if open_items:
        reasons.append("还有未回应的质疑。")
    if "post_war_room" not in called:
        body = "独立审查放行。" if passed else "独立审查不予签发。\n" + "\n".join(reasons)
        return _calls([("post_war_room", {"body": body, "disagreement": not passed, "disagreement_tag": None if passed else "review_rejection"})])
    return _final({"passed": passed, "reasons": reasons, "gaps": gaps})


def _specialist(called: list[str], payloads: list[dict], blob: str) -> LLMTurn:
    if "search_statutes" not in called:
        return _calls([("search_statutes", {"topics": ["employment_relationship"], "query": "劳动关系", "limit": 4})])
    if "post_war_room" not in called:
        ids = [article["id"] for payload in payloads for article in payload.get("articles") or []]
        return _calls([("post_war_room", {"body": "补强意见：优先补考勤、主管安排和缺失月份的工资凭证。可引用 " + "、".join(ids)})])
    ids = [article["id"] for payload in payloads for article in payload.get("articles") or []]
    return _final({"statute_ids": ids, "mandate": "说明还要补哪些履行证据"})


def _gate(called: list[str], payloads: list[dict], blob: str) -> LLMTurn:
    review_passed = '"review_passed": true' in blob
    if review_passed:
        if "list_citations" not in called:
            return _calls([("list_citations", {})])
        citations = []
        for payload in payloads:
            citations.extend(payload.get("items") or [])
        return _final(
            {
                "passed": True,
                "plan_markdown": _draft("维权行动方案", citations),
                "application_markdown": _draft("劳动仲裁申请书（草稿）", citations),
            }
        )
    if "spawn_agent" not in called and ("no_attendance" in blob or "no_management" in blob):
        return _calls(
            [
                (
                    "spawn_agent",
                    {
                        "name": "劳动关系补强专员",
                        "role": "事实劳动关系履行证据补强",
                        "mandate": "说明还要补哪些履行证据，只引用检索到的条文。",
                        "tool_allowlist": ["search_statutes", "list_facts", "list_evidence", "cite_evidence", "post_war_room"],
                    },
                )
            ]
        )
    if "spawn_agent" in called and "dispatch_task" not in called:
        slug = next((item.get("slug") for item in payloads if item.get("slug")), "")
        if not slug:
            return _final({"passed": False, "needs_user": True, "specialist_task": None})
        return _calls([("dispatch_task", {"target_slug": slug, "mandate": "列出仍须补充的履行证据。", "task_kind": "specialist_work"})])
    task_id = next((item.get("task_id") for item in payloads if item.get("task_id")), None)
    return _final({"passed": False, "needs_user": True, "specialist_task": task_id})


def _close(called: list[str], payloads: list[dict], blob: str) -> LLMTurn:
    if "create_action_item" not in called and "set_case_status" not in called:
        gaps = [item for item in (_structured_gaps(blob) or _gap_list(blob)) if item.get("severity") == "blocking"]
        titles = {
            "missing_pay_record": "请补充缺失月份的工资支付记录",
            "no_attendance": "请补充考勤或上班打卡记录",
            "no_management": "请补充主管安排工作的记录",
            "work_period_unclear": "请书面确认用工起止日期",
            "model_only_gap": "请补充模型指出的材料",
        }
        calls = []
        for gap in gaps:
            calls.append(
                (
                    "create_action_item",
                    {
                        "action_kind": gap["code"],
                        "title": titles.get(gap["code"], "请补充能闭合证据链的材料"),
                        "detail": gap["detail"] + " 你可以上传可检索文本；演示案件也可以提交补充证据包。",
                        "required_kind": "file",
                    },
                )
            )
        if not calls:
            calls.append(("create_action_item", {"action_kind": "answer_challenges", "title": "请补充能回应对方质疑的材料", "detail": "审查未通过。", "required_kind": "text"}))
        calls.append(("notify_user", {"body": "独立审查没有放行，所以我还不能把方案和申请书给你。请按待办补材料。", "dedupe_key": "review-block"}))
        calls.append(("set_case_status", {"status": "waiting_user", "lifecycle_stage": "对抗审查"}))
        calls.append(("post_war_room", {"body": "已进入 waiting_user。未完成的下游任务保持挂起，直到补件事件。"}))
        return _calls(calls)
    ids = [item["id"] for item in payloads if item.get("title")]
    return _final({"actions": ids})


def _challenge_items(payloads: list[dict]) -> list[dict]:
    found = []
    for payload in payloads:
        for item in payload.get("items") or []:
            if isinstance(item, dict) and "disagreement_tag" in item:
                found.append(item)
    return found


def _structured_gaps(blob: str) -> list[dict]:
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        return []
    for item in data.get("upstream_outputs") or []:
        output = item.get("output") if isinstance(item, dict) else None
        if isinstance(output, dict) and isinstance(output.get("gaps"), list):
            return output["gaps"]
        if isinstance(output, str):
            try:
                parsed = json.loads(_unwrap_untrusted(output))
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and isinstance(parsed.get("gaps"), list):
                return parsed["gaps"]
    review = data.get("review") if isinstance(data.get("review"), dict) else None
    if review and isinstance(review.get("gaps"), list):
        return review["gaps"]
    return []


_SELF_NOTE_MARKERS = ("当事人本人", "未签字", "无公章", "无第三方来源")


def _is_self_note(filename: str, text: str) -> bool:
    blob = f"{filename}\n{text}"
    return any(marker in blob for marker in _SELF_NOTE_MARKERS)


def _reliable_corpus(blob: str) -> str:
    """Ignore a party's own unsigned note. Paraphrases in third-party records still count."""
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        return blob
    evidence_context = data.get("evidence_context")
    if not isinstance(evidence_context, str) or not evidence_context:
        return blob
    context = _unwrap_untrusted(evidence_context)
    pattern = re.compile(
        r"<<<UNTRUSTED_EVIDENCE\u200b?>>>.*?\n(.*?)\n<<<END_UNTRUSTED_EVIDENCE\u200b?>>>",
        re.DOTALL,
    )
    blocks = pattern.findall(context)
    if not blocks:
        return context
    return "\n".join(block for block in blocks if not _is_self_note("", block))


def _has_attendance(text: str) -> bool:
    return bool(re.search(r"上班打卡\s+\d{2}:\d{2}", text) or re.search(r"签到\s+\d{2}:\d{2}", text))


def _has_management(text: str) -> bool:
    if "按我排班" in text or "听我安排" in text:
        return True
    return "店长" in text and ("班表" in text or "由你负责" in text or "请假" in text)


def _has_june_wage(text: str) -> bool:
    if "补发2026年6月工资" in text or "2026年6月工资" in text:
        return True
    return bool(re.search(r"对应月份：2026-06；金额：\d+元；备注：[^\n；]*工资", text))


def _gap_list(blob: str, additional_evidence: str = "") -> list[dict]:
    if "model_only_gap" in blob and "evidence_analysis" not in _task_kind_from_blob(blob):
        return [{"code": "model_only_gap", "severity": "blocking", "detail": "模型认定的缺口"}]
    text = f"{_reliable_corpus(blob)}\n{additional_evidence}"
    gaps = []
    if not _has_attendance(text):
        gaps.append({"code": "no_attendance", "severity": "blocking", "detail": "缺少带签到或上班打卡时间的第三方考勤记录。"})
    if not _has_management(text):
        gaps.append({"code": "no_management", "severity": "blocking", "detail": "缺少店长或主管安排工作的第三方记录。"})
    if not _has_june_wage(text) and "主张月工资" in text:
        gaps.append({"code": "missing_pay_record", "severity": "blocking", "detail": "用工期间内 2026-06 既无工资用途的支付记录，也不在明确欠付月份中。"})
    if "服务费" in text:
        gaps.append({"code": "service_fee_label", "severity": "warning", "detail": "部分转账备注是服务费或劳务费。"})
    return gaps


def _task_kind_from_blob(blob: str) -> str:
    return blob


def _draft(title: str, citations: list[dict]) -> str:
    lines = [DISCLAIMER, "", f"# {title}", ""]
    if "仲裁申请书" in title:
        lines.extend(
            [
                "## 申请人",
                "姓名：[待核验]；性别：[待核验]；年龄：[待核验]；职业：[待核验]",
                "工作单位：[待核验]；住所：[待核验]；通讯地址：[待核验]；联系电话：[待核验]",
                "",
                "## 被申请人",
                "名称：[待核验]；住所：[待核验]；法定代表人：[待核验]；职务：[待核验]",
                "",
                "## 仲裁请求",
                "1. 请求支付欠付工资[待核验]。",
                "",
                "## 事实与理由",
                "申请人主张与被申请人存在劳动关系，工资支付情况须结合材料核验。",
                "",
                "## 证据和证据来源",
                "1. 本案已上传的工资与考勤材料（原件来源：[待核验]）。",
                "",
                "证人姓名和住所：无。",
                "",
            ]
        )
    for item in citations:
        if not item.get("statute_name"):
            continue
        flag = " [待核验]" if item.get("needs_verification") else ""
        lines.append(f"《{item['statute_name']}》{item['article_no']}{flag}")
        lines.append(f"> {item.get('text') or ''}")
        lines.append(item.get("conclusion") or "")
        lines.append("")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def _task_kind(messages: list[dict]) -> str:
    for message in messages:
        if message.get("role") != "user":
            continue
        match = re.search(r'"task_kind":\s*"([^"]+)"', message.get("content") or "")
        if match:
            return match.group(1)
    return ""


def _called(messages: list[dict]) -> list[str]:
    names: list[str] = []
    for message in messages:
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if function.get("name"):
                names.append(function["name"])
    return names


def _unwrap_untrusted(content: str) -> str:
    if not content.startswith(BEGIN):
        return content
    newline = content.find("\n")
    end = content.rfind(f"\n{END}")
    if newline >= 0 and end > newline:
        return content[newline + 1 : end]
    return content


def _payloads(messages: list[dict]) -> list[dict]:
    found = []
    for message in messages:
        if message.get("role") != "tool":
            continue
        content = _unwrap_untrusted(message.get("content") or "{}")
        try:
            found.append(json.loads(content))
        except json.JSONDecodeError:
            found.append({})
    return found


def _blob(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content") or ""
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("task_kind"):
            return content
    return "\n".join(message.get("content") or "" for message in messages if message.get("role") == "user")


def _calls(pairs: list[tuple[str, dict]]) -> LLMTurn:
    return LLMTurn(
        content=None,
        tool_calls=[ToolCall(id=f"call_{index}", name=name, arguments=args) for index, (name, args) in enumerate(pairs, start=1)],
    )


def _final(payload: dict) -> LLMTurn:
    return LLMTurn(content=json.dumps(payload, ensure_ascii=False), tool_calls=[])
