import json

from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.db import session as open_session
from app.models import AuditLog, Case

router = APIRouter(prefix="/api/cases", tags=["audit"])


@router.get("/{case_id}/audit")
def list_audit(case_id: str) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        rows = db.exec(select(AuditLog).where(AuditLog.case_id == case_id).order_by(AuditLog.created_at.desc())).all()
        return {
            "entries": [
                {
                    "id": row.id,
                    "case_id": row.case_id,
                    "actor": row.actor,
                    "action": row.action,
                    "payload": json.loads(row.payload_json or "{}"),
                    "created_at": row.created_at,
                }
                for row in rows
            ]
        }
