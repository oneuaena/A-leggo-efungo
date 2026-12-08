"""Bounded, case-scoped Bot groups and one-shot reply task scheduling."""

from __future__ import annotations

import json
from functools import wraps
from threading import RLock
from uuid import uuid4

from sqlmodel import select

from app.audit import write_audit
from app.clock import now_iso
from app.message_bus import message_payload, publish
from app.models import AgentDefinition, AgentTask, BotGroup, Case, Message
from app.services.roster import case_roster
from app.services.tasks import add_task

MAX_GROUPS_PER_CASE = 10
MAX_GROUP_RECORDS_PER_CASE = 50
MIN_GROUP_MEMBERS = 2
MAX_GROUP_MEMBERS = 6
MAX_GROUP_MESSAGES = 200
MAX_PENDING_GROUP_REPLIES_PER_CASE = 12
MAX_GROUP_MESSAGE_CHARS = 4000
GROUP_HISTORY_LIMIT = 30
MAX_RELAY_RESPONDERS = 3
REGION_REANALYSIS_PENDING_REASON = (
    "案件地点变更后的完整法规复核尚未完成；若尚未启动，请在案卷页点击“重新启动团队分析”；"
    "复核完成后再创建或使用 Bot 群聊。"
)
_group_mutation_lock = RLock()


def _serialize_group_mutation(function):
    """Keep per-case group quotas and one-shot dispatch coherent in one process."""

    @wraps(function)
    def wrapped(*args, **kwargs):
        with _group_mutation_lock:
            return function(*args, **kwargs)

    return wrapped


def group_channel(group_id: str) -> str:
    return f"group:{group_id}"


def dump_group(group: BotGroup) -> dict:
    return {
        "id": group.id,
        "case_id": group.case_id,
        "name": group.name,
        "purpose": group.purpose,
        "reply_mode": group.reply_mode or "roundtable",
        "member_slugs": list(group.member_slugs or []),
        "created_by": group.created_by,
        "created_by_name": group.created_by_name,
        "status": group.status,
        "created_at": group.created_at,
    }


def _active_definitions(session, case_id: str) -> dict[str, AgentDefinition]:
    rows = case_roster(session, case_id)
    for row in rows:
        session.refresh(row)
    return {row.slug: row for row in rows if row.status == "active"}


def _resolve_members(session, case_id: str, requested: list[str], creator_slug: str | None) -> tuple[list[str], str | None]:
    active = _active_definitions(session, case_id)
    members = list(dict.fromkeys((slug or "").strip() for slug in requested if (slug or "").strip()))
    if creator_slug and creator_slug != "user":
        creator = active.get(creator_slug)
        if creator is None:
            return [], "创建者必须是本案启用中的 Bot"
        members = list(dict.fromkeys([creator_slug, *members]))
    if len(members) < MIN_GROUP_MEMBERS:
        return [], f"群聊至少需要 {MIN_GROUP_MEMBERS} 名本案启用中的 Bot"
    if len(members) > MAX_GROUP_MEMBERS:
        return [], f"群聊最多 {MAX_GROUP_MEMBERS} 名成员"
    missing = [slug for slug in members if slug not in active]
    if missing:
        return [], f"这些成员不是本案启用中的 Bot：{', '.join(missing)}"
    return members, None


def _active_group_members(session, group: BotGroup) -> list[str]:
    active = _active_definitions(session, group.case_id)
    return [slug for slug in (group.member_slugs or []) if slug in active]


def _wave_members(session, group: BotGroup, *, exclude_sender: str | None = None) -> list[str]:
    members = [slug for slug in _active_group_members(session, group) if slug != exclude_sender]
    if (group.reply_mode or "roundtable") == "relay":
        return members[:1]
    return members


def _pending_group_reply_count(session, case_id: str) -> int:
    rows = session.exec(
        select(AgentTask).where(
            AgentTask.case_id == case_id,
            AgentTask.task_kind == "group_reply",
            AgentTask.status.in_(["queued", "running", "waiting_dep"]),
        )
    ).all()
    return len(rows)


def _queue_group_replies(
    session,
    group: BotGroup,
    trigger_message: Message,
    enqueue,
    *,
    exclude_sender: str | None = None,
) -> list[dict]:
    members = _wave_members(session, group, exclude_sender=exclude_sender)
    if _pending_group_reply_count(session, group.case_id) + len(members) > MAX_PENDING_GROUP_REPLIES_PER_CASE:
        raise ValueError(f"群聊回复队列已达到每案 {MAX_PENDING_GROUP_REPLIES_PER_CASE} 个上限，请等当前回复完成")
    tasks: list[AgentTask] = []
    for slug in members:
        input_ref = json.dumps(
            {
                "group_id": group.id,
                "trigger_message_id": trigger_message.id,
                "group_generation": int(group.generation or 0),
                "visited_slugs": [slug],
                "handoff_count": 0,
                "handoff_used": False,
            },
            ensure_ascii=False,
        )
        task = add_task(
            session,
            case_id=group.case_id,
            agent_id=slug,
            task_kind="group_reply",
            input_ref=input_ref,
            expected_output=(
                "阅读本群限长历史，仅对触发消息发出一条简短群内回复；接力群可显式移交给一名尚未参与的成员。"
                if (group.reply_mode or "roundtable") == "relay"
                else "阅读本群限长历史，仅对触发消息发出一条简短群内回复。"
            ),
            commit=False,
        )
        tasks.append(task)
    if tasks:
        session.commit()
        if enqueue is not None:
            for task in tasks:
                enqueue(task.id)
    return [_task_dump(task, trigger_message.id) for task in tasks]


def _task_dump(task: AgentTask, trigger_message_id: str, reply_message_id: str | None = None) -> dict:
    return {
        "id": task.id,
        "agent_id": task.agent_id,
        "status": task.status,
        "progress": task.progress,
        "trigger_message_id": trigger_message_id,
        "reply_message_id": reply_message_id,
    }


@_serialize_group_mutation
def create_bot_group(
    session,
    *,
    case_id: str,
    name: str,
    purpose: str = "",
    member_slugs: list[str] | None = None,
    created_by: str,
    creator_name: str | None = None,
    initial_message: str = "",
    reply_mode: str = "roundtable",
    enqueue=None,
) -> dict:
    case = session.get(Case, case_id)
    if case is None or case.status == "deleting":
        return {"ok": False, "reason": "案件不存在"}
    session.refresh(case)
    if case.region_reanalysis_required:
        return {"ok": False, "reason": REGION_REANALYSIS_PENDING_REASON}
    clean_name = (name or "").strip()
    clean_purpose = (purpose or "").strip()
    clean_initial = (initial_message or "").strip()
    if reply_mode not in {"roundtable", "relay"}:
        return {"ok": False, "reason": "群聊回复模式无效"}
    if not clean_name or len(clean_name) > 80:
        return {"ok": False, "reason": "群聊名称长度必须为 1–80 个字符"}
    if len(clean_purpose) > 500:
        return {"ok": False, "reason": "群聊用途不能超过 500 个字符"}
    if len(clean_initial) > MAX_GROUP_MESSAGE_CHARS:
        return {"ok": False, "reason": f"群聊消息不能超过 {MAX_GROUP_MESSAGE_CHARS} 个字符"}
    members, problem = _resolve_members(session, case_id, member_slugs or [], created_by)
    if problem:
        return {"ok": False, "reason": problem}
    groups = session.exec(select(BotGroup).where(BotGroup.case_id == case_id)).all()
    active_groups = [row for row in groups if row.status == "active"]
    if len(groups) >= MAX_GROUP_RECORDS_PER_CASE:
        return {"ok": False, "reason": f"每案最多保留 {MAX_GROUP_RECORDS_PER_CASE} 个群聊记录"}
    if len(active_groups) >= MAX_GROUPS_PER_CASE:
        return {"ok": False, "reason": f"每案最多创建 {MAX_GROUPS_PER_CASE} 个启用中的群聊"}
    if any(row.name.casefold() == clean_name.casefold() for row in active_groups):
        return {"ok": False, "reason": "本案已有同名群聊"}
    if clean_initial:
        replies = [slug for slug in members if created_by == "user" or slug != created_by]
        if reply_mode == "relay":
            replies = replies[:1]
        if _pending_group_reply_count(session, case_id) + len(replies) > MAX_PENDING_GROUP_REPLIES_PER_CASE:
            return {
                "ok": False,
                "reason": f"群聊回复队列已达到每案 {MAX_PENDING_GROUP_REPLIES_PER_CASE} 个上限，请等当前回复完成",
            }
    group = BotGroup(
        id=str(uuid4()),
        case_id=case_id,
        name=clean_name,
        purpose=clean_purpose,
        reply_mode=reply_mode,
        member_slugs=members,
        created_by=created_by,
        created_by_name=creator_name or created_by,
        status="active",
        created_at=now_iso(),
    )
    session.add(group)
    write_audit(
        session,
        case_id=case_id,
        actor=created_by,
        action="bot_group_created",
        payload={
            "group_id": group.id,
            "name": clean_name,
            "member_slugs": members,
            "purpose": clean_purpose,
            "reply_mode": reply_mode,
        },
        commit=False,
    )
    session.commit()
    session.refresh(group)
    initial_payload = None
    tasks: list[dict] = []
    if clean_initial:
        posted = post_bot_group_message(
            session,
            case_id=case_id,
            group_id=group.id,
            sender=created_by,
            sender_name=creator_name or created_by,
            body=clean_initial,
            enqueue=enqueue,
            trigger_replies=True,
            exclude_sender=created_by if created_by != "user" else None,
            actor_action="bot_group_opening_message",
        )
        if not posted.get("ok"):
            group.status = "archived"
            group.generation = int(group.generation or 0) + 1
            session.add(group)
            write_audit(
                session,
                case_id=case_id,
                actor=created_by,
                action="bot_group_creation_failed",
                payload={"group_id": group.id, "reason": posted.get("reason") or "opening_message_failed"},
                commit=False,
            )
            session.commit()
            return posted
        initial_payload = posted["message"]
        tasks = posted["tasks"]
    return {"ok": True, "group": dump_group(group), "initial_message": initial_payload, "tasks": tasks}


@_serialize_group_mutation
def post_bot_group_message(
    session,
    *,
    case_id: str,
    group_id: str,
    sender: str,
    sender_name: str,
    body: str,
    enqueue=None,
    trigger_replies: bool = False,
    exclude_sender: str | None = None,
    addresses_message_id: str | None = None,
    expected_generation: int | None = None,
    dedupe_key: str | None = None,
    actor_action: str = "bot_group_message_posted",
) -> dict:
    group = session.get(BotGroup, group_id)
    if group is None or group.case_id != case_id or group.status != "active":
        return {"ok": False, "reason": "找不到本案启用中的群聊"}
    case = session.get(Case, case_id)
    if case is None:
        return {"ok": False, "reason": "案件不存在"}
    session.refresh(group)
    session.refresh(case)
    if group.status != "active" or case.status == "deleting":
        return {"ok": False, "reason": "案件不存在"}
    if case.region_reanalysis_required:
        return {"ok": False, "reason": REGION_REANALYSIS_PENDING_REASON}
    if expected_generation is not None and int(group.generation or 0) != expected_generation:
        return {"ok": False, "reason": "群聊已归档并恢复，取消归档前的迟到回复"}
    clean_body = (body or "").strip()
    if not clean_body or len(clean_body) > MAX_GROUP_MESSAGE_CHARS:
        return {"ok": False, "reason": f"群聊消息必须为 1–{MAX_GROUP_MESSAGE_CHARS} 个字符"}
    if sender != "user":
        active = _active_definitions(session, case_id)
        if sender not in (group.member_slugs or []) or sender not in active:
            return {"ok": False, "reason": "发言者必须是本群中启用的本案 Bot"}
    count = len(
        session.exec(
            select(Message).where(Message.case_id == case_id, Message.channel == group_channel(group_id))
        ).all()
    )
    if count >= MAX_GROUP_MESSAGES:
        return {"ok": False, "reason": f"每个群聊最多保留 {MAX_GROUP_MESSAGES} 条消息"}
    members = _active_group_members(session, group) if trigger_replies else []
    if trigger_replies:
        members = _wave_members(session, group, exclude_sender=exclude_sender)
        if _pending_group_reply_count(session, case_id) + len(members) > MAX_PENDING_GROUP_REPLIES_PER_CASE:
            return {
                "ok": False,
                "reason": f"群聊回复队列已达到每案 {MAX_PENDING_GROUP_REPLIES_PER_CASE} 个上限，请等当前回复完成",
            }
        if count + 1 + len(members) > MAX_GROUP_MESSAGES:
            return {
                "ok": False,
                "reason": f"当前群聊剩余消息容量不足，无法发送消息并容纳最多 {len(members)} 条回复",
            }
    message = publish(
        session,
        case_id=case_id,
        channel=group_channel(group_id),
        sender=sender,
        sender_name=sender_name,
        body=clean_body,
        proactive=False,
        addresses_message_id=addresses_message_id,
        dedupe_key=dedupe_key,
    )
    write_audit(
        session,
        case_id=case_id,
        actor=sender,
        action=actor_action,
        payload={"group_id": group_id, "message_id": message.id, "body_chars": len(clean_body)},
    )
    tasks: list[dict] = []
    if trigger_replies:
        tasks = _queue_group_replies(
            session,
            group,
            message,
            enqueue,
            exclude_sender=exclude_sender,
        )
    return {"ok": True, "message": message_payload(message, sender_name), "tasks": tasks}


@_serialize_group_mutation
def handoff_group_reply(
    session,
    *,
    case_id: str,
    task_id: str,
    sender_slug: str,
    target_slug: str,
    reason: str,
) -> dict:
    """Queue one explicit, bounded relay from the currently running group task."""
    source = session.get(AgentTask, task_id)
    if source is None:
        return {"ok": False, "reason": "找不到当前群聊回复任务"}
    session.refresh(source)
    if (
        source.case_id != case_id
        or source.agent_id != sender_slug
        or source.task_kind != "group_reply"
        or source.status != "running"
    ):
        return {"ok": False, "reason": "只能从当前运行中的本案群聊回复任务移交"}
    try:
        details = json.loads(source.input_ref or "{}")
    except json.JSONDecodeError:
        return {"ok": False, "reason": "当前群聊回复任务状态无效"}
    group_id = details.get("group_id")
    trigger_id = details.get("trigger_message_id")
    visited = details.get("visited_slugs")
    if not isinstance(group_id, str) or not isinstance(trigger_id, str) or not isinstance(visited, list):
        return {"ok": False, "reason": "当前群聊回复任务缺少接力状态"}
    group = session.get(BotGroup, group_id)
    trigger = session.get(Message, trigger_id)
    case = session.get(Case, case_id)
    if group is not None:
        session.refresh(group)
    if case is not None:
        session.refresh(case)
    if (
        group is None
        or group.case_id != case_id
        or group.status != "active"
        or (group.reply_mode or "roundtable") != "relay"
        or int(group.generation or 0) != int(details.get("group_generation") or 0)
        or case is None
        or case.status == "deleting"
        or case.region_reanalysis_required
        or trigger is None
        or trigger.case_id != case_id
        or trigger.channel != group_channel(group_id)
        or sender_slug not in (group.member_slugs or [])
        or not _active_definitions(session, case_id).get(sender_slug)
    ):
        return {"ok": False, "reason": "群聊已不可用，或此群没有启用接力回复"}
    if details.get("handoff_used"):
        return {"ok": False, "reason": "每名成员在一次接力中只能移交一次"}
    handoff_count = details.get("handoff_count", 0)
    if not isinstance(handoff_count, int) or isinstance(handoff_count, bool):
        handoff_count = 0
    if len(visited) >= MAX_RELAY_RESPONDERS or handoff_count >= MAX_RELAY_RESPONDERS - 1:
        return {"ok": False, "reason": f"本次接力最多由 {MAX_RELAY_RESPONDERS} 名成员回复，已达到上限"}
    target_slug = (target_slug or "").strip()
    active = _active_definitions(session, case_id)
    if target_slug not in (group.member_slugs or []) or target_slug not in active:
        return {"ok": False, "reason": "移交对象必须是本群启用中的成员 Bot"}
    if target_slug in visited:
        return {"ok": False, "reason": "移交对象已经参与过本次接力"}
    pending = _pending_group_reply_count(session, case_id)
    if pending + 1 > MAX_PENDING_GROUP_REPLIES_PER_CASE:
        return {"ok": False, "reason": f"群聊回复队列已达到每案 {MAX_PENDING_GROUP_REPLIES_PER_CASE} 个上限"}
    group_messages = session.exec(
        select(Message).where(Message.case_id == case_id, Message.channel == group_channel(group_id))
    ).all()
    pending_group_tasks = session.exec(
        select(AgentTask).where(
            AgentTask.case_id == case_id,
            AgentTask.task_kind == "group_reply",
            AgentTask.status.in_(["queued", "running", "waiting_dep"]),
        )
    ).all()
    pending_for_group = 0
    for row in pending_group_tasks:
        try:
            if json.loads(row.input_ref or "{}").get("group_id") == group_id:
                pending_for_group += 1
        except json.JSONDecodeError:
            continue
    if len(group_messages) + pending_for_group + 1 > MAX_GROUP_MESSAGES:
        return {"ok": False, "reason": "群聊剩余消息容量不足，不能再安排接力回复"}

    clean_reason = (reason or "").strip()[:500]
    next_details = {
        **details,
        "visited_slugs": [*visited, target_slug],
        "handoff_count": handoff_count + 1,
        "handoff_reason": clean_reason,
        "handoff_from": sender_slug,
        "handoff_used": False,
    }
    target_task = add_task(
        session,
        case_id=case_id,
        agent_id=target_slug,
        task_kind="group_reply",
        depends_on=[source.id],
        input_ref=json.dumps(next_details, ensure_ascii=False),
        expected_output="阅读触发消息、此前接力成员的意见和移交原因，给出一条简短群内回复；如仍需其他成员意见，可再移交一次。",
        commit=False,
    )
    details["handoff_used"] = True
    details["handoff_target"] = target_slug
    details["handoff_reason"] = clean_reason
    source.input_ref = json.dumps(details, ensure_ascii=False)
    source.updated_at = now_iso()
    session.add(source)
    session.add(target_task)
    write_audit(
        session,
        case_id=case_id,
        actor=sender_slug,
        action="bot_group_reply_handoff",
        payload={
            "group_id": group_id,
            "trigger_message_id": trigger_id,
            "source_task_id": source.id,
            "target_task_id": target_task.id,
            "target_slug": target_slug,
            "handoff_count": handoff_count + 1,
            "reason_chars": len(clean_reason),
        },
        commit=False,
    )
    session.commit()
    return {"ok": True, "task": _task_dump(target_task, trigger_id), "target_slug": target_slug}


def group_messages_and_tasks(session, case_id: str, group_id: str) -> dict | None:
    group = session.get(BotGroup, group_id)
    if group is None or group.case_id != case_id:
        return None
    rows = session.exec(
        select(Message)
        .where(Message.case_id == case_id, Message.channel == group_channel(group_id))
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(MAX_GROUP_MESSAGES)
    ).all()
    rows.reverse()
    names = {row.slug: row.display_name for row in case_roster(session, case_id)}
    names["user"] = "你"
    message_dicts = [message_payload(row, names.get(row.sender, row.sender)) for row in rows]
    reply_message_by_pair = {
        (row.sender, row.addresses_message_id): row.id
        for row in rows
        if row.addresses_message_id
    }
    tasks = session.exec(
        select(AgentTask)
        .where(AgentTask.case_id == case_id, AgentTask.task_kind == "group_reply")
        .order_by(AgentTask.created_at.desc())
    ).all()
    trigger_ids: set[str] = set()
    task_rows: list[tuple[AgentTask, str]] = []
    for task in tasks:
        try:
            details = json.loads(task.input_ref or "{}")
        except json.JSONDecodeError:
            continue
        if details.get("group_id") != group_id:
            continue
        trigger_id = details.get("trigger_message_id")
        if not isinstance(trigger_id, str):
            continue
        task_rows.append((task, trigger_id))
        trigger_ids.add(trigger_id)
        if len(trigger_ids) >= 50:
            break
    return {
        "group": dump_group(group),
        "messages": message_dicts,
        "tasks": [
            _task_dump(task, trigger_id, reply_message_by_pair.get((task.agent_id, trigger_id)))
            for task, trigger_id in reversed(task_rows)
        ],
    }


def archive_bot_group(session, case_id: str, group_id: str, *, actor: str = "user") -> dict:
    group = session.get(BotGroup, group_id)
    if group is None or group.case_id != case_id:
        return {"ok": False, "reason": "群聊不存在"}
    if group.status == "archived":
        return {"ok": True, "group": dump_group(group)}
    group.status = "archived"
    group.generation = int(group.generation or 0) + 1
    session.add(group)
    tasks = session.exec(
        select(AgentTask).where(
            AgentTask.case_id == case_id,
            AgentTask.task_kind == "group_reply",
            AgentTask.status.in_(["queued", "waiting_dep", "running"]),
        )
    ).all()
    suspended: list[str] = []
    for task in tasks:
        try:
            details = json.loads(task.input_ref or "{}")
        except json.JSONDecodeError:
            continue
        if details.get("group_id") != group_id:
            continue
        task.status = "suspended"
        task.updated_at = now_iso()
        session.add(task)
        suspended.append(task.id)
    write_audit(
        session,
        case_id=case_id,
        actor=actor,
        action="bot_group_archived",
        payload={"group_id": group_id, "suspended_task_ids": suspended},
        commit=False,
    )
    session.commit()
    session.refresh(group)
    return {"ok": True, "group": dump_group(group)}


def restore_bot_group(session, case_id: str, group_id: str, *, actor: str = "user") -> dict:
    group = session.get(BotGroup, group_id)
    if group is None or group.case_id != case_id:
        return {"ok": False, "reason": "群聊不存在"}
    if group.status == "active":
        return {"ok": True, "group": dump_group(group)}
    active_groups = session.exec(
        select(BotGroup).where(BotGroup.case_id == case_id, BotGroup.status == "active")
    ).all()
    if len(active_groups) >= MAX_GROUPS_PER_CASE:
        return {"ok": False, "reason": f"每案最多创建 {MAX_GROUPS_PER_CASE} 个启用中的群聊"}
    active_members = _active_group_members(session, group)
    if len(active_members) < MIN_GROUP_MEMBERS:
        return {"ok": False, "reason": f"恢复群聊至少需要 {MIN_GROUP_MEMBERS} 名仍启用的成员"}
    group.member_slugs = active_members
    group.status = "active"
    group.generation = int(group.generation or 0) + 1
    session.add(group)
    write_audit(
        session,
        case_id=case_id,
        actor=actor,
        action="bot_group_restored",
        payload={"group_id": group_id, "member_slugs": active_members},
        commit=False,
    )
    session.commit()
    session.refresh(group)
    return {"ok": True, "group": dump_group(group)}
