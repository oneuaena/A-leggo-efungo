"""Slash skills, bot templates, and scheduled case check-ins."""

import re
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import select

from app.clock import now_iso
from app.db import session as open_session
from app.models import BotRoutine, BotSkill, Case
from app.services.bot_features import (
    create_or_update_routine,
    create_custom_routine,
    cancel_routine_run,
    get_bot_skill,
    instantiate_bot_template,
    list_bot_skills,
    list_bot_templates,
    list_case_routines,
    list_case_routine_runs,
    routine_payload,
    run_case_routine_now,
    update_routine,
)

router = APIRouter(tags=["bot-features"])
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


class BotSkillCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=40)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    prompt: str = Field(min_length=1, max_length=4000)


class BotSkillPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=240)
    prompt: str | None = Field(default=None, min_length=1, max_length=4000)
    enabled: bool | None = None


class RoutineCreate(BaseModel):
    kind: str
    interval_minutes: int = Field(default=1440, ge=60, le=525_600)


class RoutinePatch(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=60, le=525_600)
    title: str | None = Field(default=None, min_length=1, max_length=100)
    prompt: str | None = Field(default=None, min_length=1, max_length=4000)


class CustomRoutineCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=4000)
    interval_minutes: int = Field(default=1440, ge=60, le=525_600)


def _skill_payload(row: BotSkill) -> dict:
    return {
        "id": row.id,
        "slug": row.slug,
        "title": row.title,
        "description": row.description,
        "prompt": row.prompt,
        "enabled": bool(row.enabled),
        "created_at": row.created_at,
    }


def _case_or_404(db, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="案件不存在")
    return case


@router.get("/api/bot/skills")
def get_skills(include_disabled: bool = False) -> dict:
    with open_session() as db:
        return {
            "skills": [
                _skill_payload(row)
                for row in list_bot_skills(db, enabled_only=not include_disabled)
            ]
        }


@router.post("/api/bot/skills")
def create_skill(body: BotSkillCreate) -> dict:
    slug = body.slug.strip().lower()
    if not _SLUG.fullmatch(slug):
        raise HTTPException(status_code=400, detail="slug 仅支持小写字母、数字、短横线和下划线")
    with open_session() as db:
        if get_bot_skill(db, slug) is not None or db.exec(select(BotSkill).where(BotSkill.slug == slug)).first():
            raise HTTPException(status_code=409, detail="已存在同名快捷技能")
        row = BotSkill(
            id=str(uuid4()),
            slug=slug,
            title=body.title.strip(),
            description=body.description.strip(),
            prompt=body.prompt.strip(),
            enabled=True,
            created_at=now_iso(),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"skill": _skill_payload(row)}


@router.patch("/api/bot/skills/{slug}")
def patch_skill(slug: str, body: BotSkillPatch) -> dict:
    with open_session() as db:
        row = db.exec(select(BotSkill).where(BotSkill.slug == slug)).first()
        if row is None:
            raise HTTPException(status_code=404, detail="快捷技能不存在")
        for field in ("title", "description", "prompt", "enabled"):
            value = getattr(body, field)
            if value is not None:
                setattr(row, field, value.strip() if isinstance(value, str) else value)
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"skill": _skill_payload(row)}


@router.delete("/api/bot/skills/{slug}")
def delete_skill(slug: str) -> dict:
    with open_session() as db:
        row = db.exec(select(BotSkill).where(BotSkill.slug == slug)).first()
        if row is None:
            raise HTTPException(status_code=404, detail="快捷技能不存在")
        # Keep preset slugs in the table so startup seeding does not restore them.
        row.enabled = False
        db.add(row)
        db.commit()
        return {"disabled": slug}


@router.get("/api/bot/templates")
def get_templates() -> dict:
    return {"templates": list_bot_templates()}


@router.post("/api/cases/{case_id}/bot-templates/{slug}")
def create_bot_from_template(case_id: str, slug: str) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        result = instantiate_bot_template(db, case_id, slug)
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("reason") or "未能创建专员")
        return result


@router.get("/api/cases/{case_id}/bot-routines")
def get_routines(case_id: str) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        return {"routines": list_case_routines(db, case_id)}


@router.get("/api/cases/{case_id}/bot-routine-runs")
def get_routine_runs(
    case_id: str,
    routine_id: str | None = None,
    offset: int = Query(default=0, ge=0, le=1_000_000),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        runs, total = list_case_routine_runs(
            db,
            case_id,
            routine_id=routine_id,
            offset=offset,
            limit=limit,
        )
        return {"runs": runs, "total": total, "offset": offset, "limit": limit}


@router.post("/api/cases/{case_id}/bot-routines")
def put_routine(case_id: str, body: RoutineCreate) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        try:
            if body.kind == "custom":
                raise ValueError("请使用自定义工作流接口创建多个巡检任务")
            row = create_or_update_routine(db, case_id, body.kind, body.interval_minutes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"routine": routine_payload(row)}


@router.post("/api/cases/{case_id}/bot-routines/custom")
def create_custom_case_routine(case_id: str, body: CustomRoutineCreate) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        try:
            row = create_custom_routine(
                db,
                case_id,
                title=body.title,
                prompt=body.prompt,
                interval_minutes=body.interval_minutes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"routine": routine_payload(row)}


@router.patch("/api/cases/{case_id}/bot-routines/{routine_id}")
def patch_routine(case_id: str, routine_id: str, body: RoutinePatch) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        row = db.get(BotRoutine, routine_id)
        if row is None or row.case_id != case_id:
            raise HTTPException(status_code=404, detail="巡检任务不存在")
        try:
            row = update_routine(
                db,
                row,
                enabled=body.enabled,
                interval_minutes=body.interval_minutes,
                title=body.title,
                prompt=body.prompt,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"routine": routine_payload(row)}


@router.post("/api/cases/{case_id}/bot-routines/{routine_id}/run-now")
def run_routine_now(case_id: str, routine_id: str) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
    try:
        result = run_case_routine_now(case_id, routine_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="巡检任务不存在")
    return result


@router.delete("/api/cases/{case_id}/bot-routines/{routine_id}")
def delete_routine(case_id: str, routine_id: str) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        row = db.get(BotRoutine, routine_id)
        if row is None or row.case_id != case_id:
            raise HTTPException(status_code=404, detail="巡检任务不存在")
        if row.run_claim_token:
            cancel_routine_run(
                db,
                row.run_claim_token,
                finished_at=now_iso(),
                reason="巡检在删除时被取消。",
            )
        db.delete(row)
        db.commit()
        return {"deleted": routine_id}
