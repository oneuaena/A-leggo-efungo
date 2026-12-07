from fastapi import APIRouter, HTTPException, Request
from sqlmodel import select

from app.audit import write_audit
from app.clock import now_iso
from app.db import session as open_session
from app.message_bus import notify_user
from app.models import ActionItem, Case
from app.schemas import ActionSubmit
from app.services.intake import schedule_supplement_wave

router = APIRouter(prefix="/api/cases", tags=["actions"])


@router.get("/{case_id}/actions")
def list_actions(case_id: str) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        rows = db.exec(select(ActionItem).where(ActionItem.case_id == case_id).order_by(ActionItem.created_at)).all()
        return {
            "actions": [
                {
                    "id": row.id,
                    "title": row.title,
                    "detail": row.detail,
                    "status": row.status,
                    "required_kind": row.required_kind,
                    "action_kind": row.action_kind,
                    "created_at": row.created_at,
                }
                for row in rows
            ]
        }


@router.post("/{case_id}/actions/{action_id}/submit")
async def submit_action(case_id: str, action_id: str, body: ActionSubmit, request: Request) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        action = db.get(ActionItem, action_id)
        if case is None or action is None or action.case_id != case_id:
            raise HTTPException(status_code=404, detail="待办不存在")
        if action.status != "open":
            raise HTTPException(status_code=409, detail="这份待办已经处理过")
        action.status = "resolved"
        action.resolved_at = now_iso()
        if body.note:
            action.detail = action.detail + "\n当事人补充：" + body.note.strip()
        db.add(action)
        write_audit(
            db,
            case_id=case_id,
            actor="user",
            action="action_submitted",
            payload={"action_id": action.id, "title": action.title},
            commit=False,
        )
        db.commit()
        remaining = db.exec(
            select(ActionItem).where(ActionItem.case_id == case_id, ActionItem.status == "open")
        ).all()
        if remaining:
            notify_user(
                db,
                case_id,
                f"已记下「{action.title}」。还有 {len(remaining)} 项待办没完成，我先不叫醒审查。",
                dedupe_key=f"action-ack:{action.id}",
            )
        else:
            schedule_supplement_wave(db, case, request.app.state.engine.enqueue_task)
        return {"id": action.id, "status": action.status, "remaining_open": len(remaining)}
