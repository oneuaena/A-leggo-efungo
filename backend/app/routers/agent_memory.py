"""Case-scoped review queue for Bot memory proposals."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.db import session as open_session
from app.models import Case
from app.routers.device_pairing import _require_loopback_owner
from app.schemas import AgentMemoryReview
from app.services.agent_memory import (
    archive_agent_memory, list_agent_memories, propose_writing_preferences,
    review_agent_memory, review_writing_preferences, writing_preferences,
)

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


profile_router = APIRouter(prefix="/api/profile", tags=["writing-preferences"])


class WritingPreferences(BaseModel):
    style: Literal["concise", "formal", "plain"]
    format_style: Literal["bullets", "prose", "tables"]


@profile_router.get("/writing")
def list_profile_writing(request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        return {"memories": writing_preferences(db)}


@profile_router.post("/writing")
def propose_profile_writing(request: Request, body: WritingPreferences) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        return propose_writing_preferences(db, **body.model_dump())


@profile_router.post("/writing/{memory_id}/review")
def review_profile_writing(memory_id: str, request: Request, body: AgentMemoryReview) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        try:
            return review_writing_preferences(db, memory_id, body.decision == "approve")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
