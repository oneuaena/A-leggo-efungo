"""One bounded group reply, isolated to its BotGroup channel."""

from __future__ import annotations

import json

from sqlmodel import select

from app.agents.base import RunContext
from app.agents.loop import run_model_loop
from app.clock import now_iso
from app.models import AgentDefinition, BotGroup, Message
from app.services.bot_groups import (
    GROUP_HISTORY_LIMIT,
    MAX_GROUP_MESSAGE_CHARS,
    group_channel,
    post_bot_group_message,
)
from app.services.roster import case_roster


def _suspend(ctx: RunContext, reason: str) -> None:
    del reason
    ctx.task.status = "suspended"
    ctx.task.updated_at = now_iso()
    ctx.session.add(ctx.task)
    ctx.session.commit()


async def run_group_reply(ctx: RunContext) -> None:
    try:
        input_data = json.loads(ctx.task.input_ref or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("群聊回复任务缺少有效的触发消息") from exc
    group_id = input_data.get("group_id")
    trigger_id = input_data.get("trigger_message_id")
    if not isinstance(group_id, str) or not isinstance(trigger_id, str):
        raise RuntimeError("群聊回复任务缺少群组或触发消息编号")

    group = ctx.session.get(BotGroup, group_id)
    trigger = ctx.session.get(Message, trigger_id)
    group_generation = input_data.get("group_generation")
    if not isinstance(group_generation, int) or isinstance(group_generation, bool):
        group_generation = int(group.generation or 0) if group is not None else 0
    if (
        group is None
        or group.case_id != ctx.case.id
        or group.status != "active"
        or int(group.generation or 0) != group_generation
        or trigger is None
        or trigger.case_id != ctx.case.id
        or trigger.channel != group_channel(group_id)
        or ctx.definition.slug not in (group.member_slugs or [])
    ):
        _suspend(ctx, "group_or_trigger_unavailable")
        return

    history_rows = ctx.session.exec(
        select(Message)
        .where(Message.case_id == ctx.case.id, Message.channel == group_channel(group_id))
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(GROUP_HISTORY_LIMIT)
    ).all()
    history_rows.reverse()
    if not any(row.id == trigger_id for row in history_rows):
        history_rows.append(trigger)
        history_rows = history_rows[-GROUP_HISTORY_LIMIT:]
    names = {row.slug: row.display_name for row in case_roster(ctx.session, ctx.case.id)}
    names["user"] = "你"
    history = [
        {
            "id": row.id,
            "sender": row.sender,
            "sender_name": names.get(row.sender, row.sender),
            "body": (row.body or "")[:2000],
            "created_at": row.created_at,
        }
        for row in history_rows
    ]
    visited = details.get("visited_slugs")
    if not isinstance(visited, list):
        visited = [ctx.definition.slug]
    handoff_count = details.get("handoff_count", 0)
    if not isinstance(handoff_count, int) or isinstance(handoff_count, bool):
        handoff_count = 0
    active_slugs = {
        row.slug
        for row in case_roster(ctx.session, ctx.case.id)
        if row.status == "active"
    }
    handoff_candidates = [
        slug
        for slug in (group.member_slugs or [])
        if slug in active_slugs and slug not in visited
    ]
    relay_mode = (group.reply_mode or "roundtable") == "relay"
    handoff_available = bool(
        relay_mode
        and not details.get("handoff_used")
        and handoff_count < 2
        and len(visited) < 3
        and handoff_candidates
    )
    handoff_reason = details.get("handoff_reason")
    ctx.report(35)
    result = await run_model_loop(
        ctx,
        {
            "group": {"name": group.name, "purpose": group.purpose},
            "handoff": {
                "available": handoff_available,
                "reply_mode": "relay" if relay_mode else "roundtable",
                "candidates": handoff_candidates,
                "visited_slugs": visited,
                "remaining_handoffs": max(0, 2 - handoff_count) if relay_mode else 0,
                "handoff_reason": (handoff_reason or "")[:500],
                "handoff_from": details.get("handoff_from"),
            },
            "trigger_message": {
                "id": trigger.id,
                "sender": trigger.sender,
                "body": (trigger.body or "")[:MAX_GROUP_MESSAGE_CHARS],
            },
            "history": history,
        },
    )
    answer = (result.get("answer") or "").strip()
    if not answer:
        raise RuntimeError("群聊成员没有生成回复")
    answer = answer[:MAX_GROUP_MESSAGE_CHARS]

    # Recheck immediately before publishing: an archive during the model call
    # prevents this reply from reaching the group.
    ctx.session.refresh(ctx.task)
    if ctx.task.status != "running":
        return
    ctx.session.refresh(ctx.case)
    group = ctx.session.get(BotGroup, group_id)
    if group is not None:
        ctx.session.refresh(group)
    active_definition = ctx.session.exec(
        select(AgentDefinition).where(
            AgentDefinition.case_id == ctx.case.id,
            AgentDefinition.slug == ctx.definition.slug,
            AgentDefinition.origin == "spawned",
        )
    ).first()
    if active_definition is None:
        active_definition = ctx.session.exec(
            select(AgentDefinition).where(
                AgentDefinition.slug == ctx.definition.slug,
                AgentDefinition.origin == "builtin",
            )
        ).first()
    if active_definition is not None:
        ctx.session.refresh(active_definition)
    if (
        ctx.case.status == "deleting"
        or group is None
        or group.status != "active"
        or int(group.generation or 0) != group_generation
        or active_definition is None
        or active_definition.status != "active"
    ):
        _suspend(ctx, "group_archived_or_member_disabled")
        return

    posted = post_bot_group_message(
        ctx.session,
        case_id=ctx.case.id,
        group_id=group_id,
        sender=ctx.definition.slug,
        sender_name=ctx.definition.display_name,
        body=answer,
        trigger_replies=False,
        addresses_message_id=trigger_id,
        expected_generation=group_generation,
        dedupe_key=f"group-reply:{group_id}:{trigger_id}:{ctx.definition.slug}",
        actor_action="group_reply_posted",
    )
    if not posted.get("ok"):
        reason = str(posted.get("reason") or "")
        if "找不到" in reason or "归档并恢复" in reason:
            _suspend(ctx, "group_archived_or_missing")
            return
        raise RuntimeError(posted.get("reason") or "群聊回复发送失败")
    ctx.set_output({"replied": True, "answer": answer, "message_id": posted["message"]["id"]})
