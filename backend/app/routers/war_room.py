from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.db import session as open_session
from app.message_bus import message_payload
from app.models import Case, Message
from app.services.roster import case_roster

router = APIRouter(prefix="/api/cases", tags=["war-room"])


@router.get("/{case_id}/war-room")
def war_room(case_id: str) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        names = {row.slug: row.display_name for row in case_roster(db, case_id)}
        names["user"] = "你"
        rows = db.exec(
            select(Message)
            .where(Message.case_id == case_id, Message.channel == "war_room")
            .order_by(Message.created_at)
        ).all()
        return {"messages": [message_payload(row, names.get(row.sender, row.sender)) for row in rows]}
