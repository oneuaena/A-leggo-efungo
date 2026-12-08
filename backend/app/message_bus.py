"""Case-scoped bus. Publish persists, then pushes SSE. New bots do not rewrite senders."""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

from sqlmodel import Session

from app.audit import write_audit
from app.clock import now_iso
from app.models import DomainEvent, Message
from app.sse import broadcast

_loop: asyncio.AbstractEventLoop | None = None
_notification_tasks: set[asyncio.Task] = set()


def bind_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """Remember the app loop so a sync route can push after it commits."""
    global _loop
    _loop = loop


def _schedule_broadcast(case_id: str, event: dict) -> None:
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    target = running or _loop
    if target is None or not target.is_running():
        return
    if running is target:
        running.create_task(broadcast(case_id, event))
        return
    asyncio.run_coroutine_threadsafe(broadcast(case_id, event), target)


def emit(
    session: Session,
    *,
    case_id: str,
    event_type: str,
    payload: dict,
) -> DomainEvent:
    row = DomainEvent(
        case_id=case_id,
        event_type=event_type,
        payload_json=json.dumps(payload, ensure_ascii=False),
        created_at=now_iso(),
    )
    session.add(row)
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(row)
    event = {
        "id": row.id,
        "event_type": event_type,
        "case_id": case_id,
        "payload": payload,
        "created_at": row.created_at,
    }
    _schedule_broadcast(case_id, event)
    return row


def message_payload(message: Message, sender_name: str | None = None) -> dict:
    return {
        "id": message.id,
        "case_id": message.case_id,
        "channel": message.channel,
        "sender": message.sender,
        "sender_name": sender_name or message.sender,
        "body": message.body,
        "disagreement": bool(message.disagreement),
        "disagreement_tag": message.disagreement_tag,
        "addresses_message_id": message.addresses_message_id,
        "proactive": bool(message.proactive),
        "related_action_id": message.related_action_id,
        "dedupe_key": message.dedupe_key,
        "read_at": message.read_at,
        "created_at": message.created_at,
    }


class OutboxResult:
    """A published row, plus whether this call skipped an existing dedupe key."""

    def __init__(self, message: Message, deduped: bool) -> None:
        self.message = message
        self.deduped = deduped

    def __getattr__(self, name: str):
        return getattr(self.message, name)


def publish(
    session: Session,
    *,
    case_id: str,
    channel: str,
    sender: str,
    body: str,
    disagreement: bool = False,
    disagreement_tag: str | None = None,
    addresses_message_id: str | None = None,
    proactive: bool = False,
    related_action_id: str | None = None,
    sender_name: str | None = None,
    dedupe_key: str | None = None,
) -> OutboxResult:
    if dedupe_key:
        from sqlmodel import select

        existing = session.exec(
            select(Message).where(Message.case_id == case_id, Message.dedupe_key == dedupe_key)
        ).first()
        if existing is not None:
            return OutboxResult(existing, True)
    message = Message(
        id=str(uuid4()),
        case_id=case_id,
        channel=channel,
        sender=sender,
        body=body.strip(),
        disagreement=disagreement,
        disagreement_tag=disagreement_tag,
        addresses_message_id=addresses_message_id,
        proactive=proactive,
        related_action_id=related_action_id,
        dedupe_key=dedupe_key,
        read_at=None,
        created_at=now_iso(),
    )
    session.add(message)
    write_audit(
        session,
        case_id=case_id,
        actor=sender,
        action="message",
        payload={
            "message_id": message.id,
            "channel": channel,
            "proactive": proactive,
            "disagreement": disagreement,
            "disagreement_tag": disagreement_tag,
            "related_action_id": related_action_id,
        },
        commit=False,
    )
    emit(
        session,
        case_id=case_id,
        event_type="message",
        payload=message_payload(message, sender_name),
    )
    session.refresh(message)
    return OutboxResult(message, False)


async def _dispatch_notification(case_id: str, dedupe_key: str, deadline: bool) -> None:
    from app.services.notifications import dispatch

    try:
        await asyncio.to_thread(dispatch, case_id, dedupe_key, deadline=deadline)
    except Exception:
        logging.getLogger(__name__).warning("Notification dispatch could not be scheduled")


def _start_notification(case_id: str, key: str, deadline: bool) -> None:
    if _loop is None:
        return
    task = _loop.create_task(_dispatch_notification(case_id, key, deadline))
    _notification_tasks.add(task)
    task.add_done_callback(_notification_tasks.discard)


async def drain_notifications() -> None:
    tasks = tuple(_notification_tasks)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def notify_user(
    session: Session,
    case_id: str,
    body: str,
    related_action_id: str | None = None,
    *,
    sender: str = "efango",
    sender_name: str = "Efango",
    dedupe_key: str | None = None,
) -> OutboxResult:
    """User-facing outbound. Persist the proactive row, then SSE. Same key is a no-op."""
    result = publish(
        session,
        case_id=case_id,
        channel="user",
        sender=sender,
        sender_name=sender_name,
        body=body,
        proactive=True,
        related_action_id=related_action_id,
        dedupe_key=dedupe_key,
    )
    if not result.deduped and _loop is not None and _loop.is_running():
        key = dedupe_key or result.message.id
        deadline = body.startswith("法定期间提醒")
        _loop.call_soon_threadsafe(_start_notification, case_id, key, deadline)
    return result
