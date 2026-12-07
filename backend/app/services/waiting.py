"""Notices for a waiting_user wave. Keys are scoped to this batch or action, not the whole case."""

from __future__ import annotations

from uuid import uuid4

from sqlmodel import Session, select

from app.clock import now_iso
from app.message_bus import notify_user
from app.models import ActionItem, Case


def begin_waiting_wave(session: Session, case: Case) -> str:
    batch = str(uuid4())
    case.wait_batch_id = batch
    case.reminder_sent = False
    case.status = "waiting_user"
    case.lifecycle_stage = case.lifecycle_stage or "对抗审查"
    case.updated_at = now_iso()
    session.add(case)
    session.commit()
    open_actions = session.exec(
        select(ActionItem).where(ActionItem.case_id == case.id, ActionItem.status == "open")
    ).all()
    titles = "、".join(item.title for item in open_actions) or "请补充能闭合证据链的材料"
    notify_user(
        session,
        case.id,
        f"独立审查还没有放行。这一轮要补的材料：{titles}。补齐后我会从这里继续，已经完成的法规检索先保留。",
        dedupe_key=f"waiting-summary:{case.id}:{batch}",
    )
    for action in open_actions:
        notify_user(
            session,
            case.id,
            f"待办：{action.title}。{action.detail}",
            action.id,
            dedupe_key=f"action:{case.id}:{action.id}",
        )
    return batch
