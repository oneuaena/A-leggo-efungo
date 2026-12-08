"""HTTP endpoints for case-scoped named bot chats."""

from fastapi import APIRouter, HTTPException, Request
from sqlmodel import select

from app.db import session as open_session
from app.models import BotGroup, Case
from app.schemas import BotGroupCreate, BotGroupMessageCreate
from app.services.bot_groups import (
    REGION_REANALYSIS_PENDING_REASON,
    create_bot_group,
    dump_group,
    group_messages_and_tasks,
    post_bot_group_message,
    archive_bot_group,
    restore_bot_group,
)

router = APIRouter(prefix="/api/cases", tags=["bot-groups"])


@router.get("/{case_id}/bot-groups")
def list_bot_groups(case_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        rows = db.exec(
            select(BotGroup)
            .where(BotGroup.case_id == case_id)
            .order_by(BotGroup.created_at)
        ).all()
        return {"groups": [dump_group(row) for row in rows]}


@router.post("/{case_id}/bot-groups")
def create_user_bot_group(case_id: str, body: BotGroupCreate, request: Request) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        if case.region_reanalysis_required:
            raise HTTPException(status_code=409, detail=REGION_REANALYSIS_PENDING_REASON)
        result = create_bot_group(
            db,
            case_id=case_id,
            name=body.name,
            purpose=body.purpose,
            reply_mode=body.reply_mode,
            member_slugs=body.member_slugs,
            created_by="user",
            creator_name="你",
            initial_message=body.initial_message,
            enqueue=request.app.state.engine.enqueue_task,
        )
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("reason") or "未能创建群聊")
        return {key: value for key, value in result.items() if key != "ok"}


@router.get("/{case_id}/bot-groups/{group_id}/messages")
def get_bot_group_messages(case_id: str, group_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        result = group_messages_and_tasks(db, case_id, group_id)
        if result is None:
            raise HTTPException(status_code=404, detail="群聊不存在")
        return result


@router.post("/{case_id}/bot-groups/{group_id}/messages")
def post_user_bot_group_message(
    case_id: str,
    group_id: str,
    body: BotGroupMessageCreate,
    request: Request,
) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        if case.region_reanalysis_required:
            raise HTTPException(status_code=409, detail=REGION_REANALYSIS_PENDING_REASON)
        result = post_bot_group_message(
            db,
            case_id=case_id,
            group_id=group_id,
            sender="user",
            sender_name="你",
            body=body.body,
            enqueue=request.app.state.engine.enqueue_task,
            trigger_replies=True,
        )
        if not result.get("ok"):
            reason = result.get("reason") or "群聊消息发送失败"
            status = 404 if "找不到" in reason else 409
            raise HTTPException(status_code=status, detail=reason)
        return {key: value for key, value in result.items() if key != "ok"}


@router.post("/{case_id}/bot-groups/{group_id}/archive")
def archive_user_bot_group(case_id: str, group_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        result = archive_bot_group(db, case_id, group_id)
        if not result.get("ok"):
            raise HTTPException(status_code=404, detail=result.get("reason") or "群聊不存在")
        return {"group": result["group"]}


@router.post("/{case_id}/bot-groups/{group_id}/restore")
def restore_user_bot_group(case_id: str, group_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        result = restore_bot_group(db, case_id, group_id)
        if not result.get("ok"):
            reason = result.get("reason") or "未能恢复群聊"
            raise HTTPException(status_code=409 if "最多" in reason or "需要" in reason else 404, detail=reason)
        return {"group": result["group"]}
