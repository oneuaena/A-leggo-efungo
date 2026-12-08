from fastapi import APIRouter, HTTPException, Request

from app.db import session as open_session
from app.models import Case
from app.schemas import BotCreate
from app.services.roster import case_roster, disable_agent, spawn_agent

router = APIRouter(prefix="/api/cases", tags=["bots"])


def _dump(row) -> dict:
    return {
        "id": row.id,
        "slug": row.slug,
        "display_name": row.display_name,
        "role": row.role,
        "status": row.status,
        "origin": row.origin,
        "created_by": row.created_by,
        "case_id": row.case_id,
        "tool_allowlist": list(row.tool_allowlist or []),
        "tool_denylist": list(row.tool_denylist or []),
        "created_at": row.created_at,
        "disabled_by": row.disabled_by,
        "system_prompt": row.system_prompt,
    }


@router.get("/{case_id}/bots")
def list_bots(case_id: str) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        return {"bots": [_dump(row) for row in case_roster(db, case_id)]}


@router.post("/{case_id}/bots")
def create_bot(case_id: str, body: BotCreate) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        result = spawn_agent(
            db,
            case_id=case_id,
            name=body.name,
            role=body.role,
            mandate=body.mandate,
            tool_allowlist=body.tool_allowlist,
            tool_denylist=body.tool_denylist,
            created_by="user",
        )
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("reason") or "未能创建专员")
        return result


@router.post("/{case_id}/bots/{bot_id}/retire")
async def retire_bot(case_id: str, bot_id: str, request: Request) -> dict:
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        result = disable_agent(
            db,
            case_id=case_id,
            agent_id=bot_id,
            actor="user",
            enqueue=request.app.state.engine.enqueue_task,
        )
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("reason") or "未能停用")
        return result
