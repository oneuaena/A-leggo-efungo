"""Case-scoped review queue for Bot memory proposals."""

from fastapi import APIRouter, HTTPException

from app.db import session as open_session
from app.models import Case
from app.schemas import AgentMemoryReview
from app.services.agent_memory import archive_agent_memory, list_agent_memories, review_agent_memory

router = APIRouter(prefix="/api/cases", tags=["agent-memory"])


@router.get("/{case_id}/agent-memories")
def get_agent_memories(case_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        return {"memories": list_agent_memories(db, case_id)}


@router.post("/{case_id}/agent-memories/{memory_id}/review")
def post_agent_memory_review(case_id: str, memory_id: str, body: AgentMemoryReview) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        result = review_agent_memory(db, case_id=case_id, memory_id=memory_id, decision=body.decision)
        if not result.get("ok"):
            reason = result.get("reason") or "审核 Bot 记忆失败"
            raise HTTPException(status_code=404 if "找不到" in reason else 409, detail=reason)
        return {"memory": result["memory"]}


@router.post("/{case_id}/agent-memories/{memory_id}/archive")
def post_agent_memory_archive(case_id: str, memory_id: str) -> dict:
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        result = archive_agent_memory(db, case_id=case_id, memory_id=memory_id)
        if not result.get("ok"):
            reason = result.get("reason") or "归档 Bot 记忆失败"
            raise HTTPException(status_code=404 if "找不到" in reason else 409, detail=reason)
        return {"memory": result["memory"]}
