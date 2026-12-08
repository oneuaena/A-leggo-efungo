import asyncio
import json

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlmodel import select

from app.db import session as open_session
from app.limits import sse_heartbeat_seconds, sse_replay_window
from app.models import Case, DomainEvent
from app.sse import case_streams_closed, subscribe, unsubscribe

router = APIRouter(prefix="/api/cases", tags=["stream"])


def _event(row: DomainEvent) -> dict:
    return {
        "id": row.id,
        "event_type": row.event_type,
        "case_id": row.case_id,
        "payload": json.loads(row.payload_json or "{}"),
        "created_at": row.created_at,
    }


def _format(event: dict) -> str:
    data = json.dumps(event, ensure_ascii=False)
    return f"id: {event['id']}\nevent: case-event\ndata: {data}\n\n"


def _last_id(header: str | None, query: str | None) -> int:
    values: list[int] = []
    for raw in (header, query):
        if raw is None or raw == "":
            continue
        try:
            values.append(int(raw))
        except ValueError:
            continue
    return max(values) if values else 0


def _paired_device_valid(request: Request, case_id: str) -> bool:
    token = getattr(request.state, "paired_device_token", None)
    if not token:
        return True
    from app.services.device_pairing import verify_device_token

    with open_session() as db:
        return verify_device_token(
            db,
            token,
            case_id=case_id,
            required_scope="case:read",
        ) is not None


@router.get("/{case_id}/stream")
async def stream_case(
    case_id: str,
    request: Request,
    last_event_id: str | None = None,
    once: bool = False,
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
):
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
    start = _last_id(last_event_id_header, last_event_id)

    async def generate():
        queue = subscribe(case_id)
        try:
            if not _paired_device_valid(request, case_id):
                yield _format({
                    "id": None,
                    "event_type": "device_revoked",
                    "case_id": case_id,
                    "payload": {"terminal": True},
                    "created_at": "",
                })
                return
            with open_session() as db:
                rows = db.exec(
                    select(DomainEvent)
                    .where(DomainEvent.case_id == case_id, DomainEvent.id > start)
                    .order_by(DomainEvent.id)
                ).all()
                window = sse_replay_window()
                # Other cases share the global id counter. A gap is only this case's own dropped rows.
                truncated = len(rows) > window
                if truncated:
                    rows = list(rows[-window:])
                replay = [_event(row) for row in rows]
            if case_streams_closed(case_id):
                yield _format({
                    "id": None,
                    "event_type": "case_deleted",
                    "case_id": case_id,
                    "payload": {"terminal": True},
                    "created_at": "",
                })
                return
            seen: set[int] = set()
            if truncated and replay:
                latest = replay[-1]["id"]
                gap = {
                    "id": None,
                    "event_type": "gap",
                    "case_id": case_id,
                    "payload": {
                        "last_event_id": start,
                        "first_available_id": replay[0]["id"],
                        "latest_id": latest,
                        "refetch": ["case", "messages", "actions", "audit"],
                    },
                    "created_at": replay[0]["created_at"],
                }
                yield f"event: case-event\ndata: {json.dumps(gap, ensure_ascii=False)}\n\n"
            elif not replay:
                caught_up = {
                    "id": None,
                    "event_type": "caught_up",
                    "case_id": case_id,
                    "payload": {"latest_id": start},
                    "created_at": "",
                }
                yield f"event: case-event\ndata: {json.dumps(caught_up, ensure_ascii=False)}\n\n"
            for event in replay:
                if await request.is_disconnected():
                    return
                if not _paired_device_valid(request, case_id):
                    yield _format({
                        "id": None,
                        "event_type": "device_revoked",
                        "case_id": case_id,
                        "payload": {"terminal": True},
                        "created_at": "",
                    })
                    return
                if case_streams_closed(case_id):
                    yield _format({
                        "id": None,
                        "event_type": "case_deleted",
                        "case_id": case_id,
                        "payload": {"terminal": True},
                        "created_at": "",
                    })
                    return
                seen.add(event["id"])
                yield _format(event)
            if once:
                return
            while True:
                if await request.is_disconnected():
                    return
                if not _paired_device_valid(request, case_id):
                    yield _format({
                        "id": None,
                        "event_type": "device_revoked",
                        "case_id": case_id,
                        "payload": {"terminal": True},
                        "created_at": "",
                    })
                    return
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=sse_heartbeat_seconds())
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    heartbeat = json.dumps({"event_type": "heartbeat"}, ensure_ascii=False)
                    yield f"event: heartbeat\ndata: {heartbeat}\n\n"
                    continue
                if event.get("event_type") == "case_deleted":
                    yield _format(event)
                    return
                event_id = event.get("id")
                if event_id in seen:
                    continue
                if isinstance(event_id, int):
                    seen.add(event_id)
                yield _format(event)
        finally:
            unsubscribe(case_id, queue)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
