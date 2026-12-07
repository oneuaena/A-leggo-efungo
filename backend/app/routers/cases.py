from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from sqlmodel import select

from app.audit import write_audit
from app.clock import now_iso
from app.db import session as open_session
from app.message_bus import notify_user
from app.models import ActionItem, Case, Evidence
from app.schemas import CaseCreate
from app.services.analytics import build_case_analytics
from app.services.case_service import case_detail, case_summary
from app.services.demo import attach_supplement, create_demo_case, list_demo_scenarios
from app.services.intake import ensure_intake, schedule_supplement_wave, schedule_user_workflow
from app.services.strategy import propose_candidate

router = APIRouter(prefix="/api/cases", tags=["cases"])

_VALID_CASE_TYPES = {"wage_arrears", "illegal_dismissal", "overtime_no_contract", "general_labor"}


def _case_or_404(db, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="案件不存在")
    return case


@router.get("")
def list_cases() -> list[dict]:
    with open_session() as db:
        rows = db.exec(select(Case).order_by(Case.updated_at.desc())).all()
        return [case_summary(db, row) for row in rows]


@router.post("")
def create_case(body: CaseCreate) -> dict:
    case_type = (body.case_type or "wage_arrears").strip()
    if case_type not in _VALID_CASE_TYPES:
        raise HTTPException(status_code=400, detail=f"不支持的案件类型：{case_type}")
    with open_session() as db:
        case = Case(
            id=str(uuid4()),
            title=body.title.strip(),
            case_type=case_type,
            status="intake",
            lifecycle_stage="接受委托",
            summary=body.summary.strip(),
            origin="manual",
            created_at=now_iso(),
            updated_at=now_iso(),
        )
        db.add(case)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="case_created",
            payload={"title": case.title, "case_type": case_type},
            commit=False,
        )
        db.commit()
        db.refresh(case)
        return case_summary(db, case)


@router.get("/demo/scenarios")
def demo_scenarios() -> dict:
    return {"items": list_demo_scenarios()}


@router.post("/demo")
async def load_demo(request: Request, scenario: str = Query(default="wage_arrears")) -> dict:
    with open_session() as db:
        try:
            case = create_demo_case(db, scenario=scenario)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="demo_loaded",
            payload={"pack": "initial", "scenario": scenario, "case_type": case.case_type},
        )
        ensure_intake(db, case.id, request.app.state.engine.enqueue_task)
        return case_detail(db, case)


@router.get("/{case_id}")
def get_case(case_id: str) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        return case_detail(db, case)


@router.post("/{case_id}/start")
async def start_case_pipeline(case_id: str, request: Request) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        if case.status != "intake":
            raise HTTPException(status_code=409, detail="当前案件已进入分析或审查阶段，无需重复启动")
        evidence_rows = db.exec(select(Evidence).where(Evidence.case_id == case.id)).all()
        parsed_rows = [row for row in evidence_rows if (row.raw_text or "").strip()]
        if not parsed_rows:
            raise HTTPException(status_code=400, detail="请先上传至少一份可提取文本的证据材料")
        ensure_intake(db, case.id, request.app.state.engine.enqueue_task)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="analysis_started",
            payload={"evidence_count": len(parsed_rows)},
        )
        db.refresh(case)
        return case_detail(db, case)


@router.post("/{case_id}/resume")
async def resume_case_pipeline(case_id: str, request: Request) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        if case.status == "waiting_user":
            raise HTTPException(status_code=409, detail="请先补充待办材料，再继续本案")
        if case.status in {"approved", "archived"}:
            raise HTTPException(status_code=409, detail="本案已完成审核，不能恢复运行")
        if not case.halted:
            raise HTTPException(status_code=409, detail="本案当前没有已停止的运行")
        if case.status == "intake":
            ensure_intake(db, case.id, request.app.state.engine.enqueue_task)
        else:
            schedule_user_workflow(db, case, request.app.state.engine.enqueue_task)
        db.refresh(case)
        return case_detail(db, case)


@router.get("/{case_id}/analytics")
def get_case_analytics(case_id: str) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        return build_case_analytics(db, case_id)


@router.post("/{case_id}/demo/supplement")
async def load_supplement(case_id: str, request: Request) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        saved = attach_supplement(db, case.id)
        actions = db.exec(select(ActionItem).where(ActionItem.case_id == case.id, ActionItem.status == "open")).all()
        for action in actions:
            action.status = "resolved"
            action.resolved_at = now_iso()
            db.add(action)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="supplement_loaded",
            payload={"files": [row.filename for row in saved]},
            commit=False,
        )
        db.commit()
        db.refresh(case)
        schedule_supplement_wave(db, case, request.app.state.engine.enqueue_task)
        db.refresh(case)
        return case_detail(db, case)


@router.post("/{case_id}/stop")
async def stop_case(case_id: str, request: Request) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        case.halted = True
        case.updated_at = now_iso()
        db.add(case)
        from app.models import AgentTask

        tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case.id)).all()
        for task in tasks:
            if task.status in {"queued", "waiting_dep", "running"}:
                task.status = "suspended"
                task.updated_at = now_iso()
                db.add(task)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="run_stopped",
            payload={},
            commit=False,
        )
        db.commit()
        request.app.state.engine.cancel_case(case_id)
        notify_user(
            db,
            case.id,
            "已停止当前运行。已经写进案卷的内容都还在，讨论室不会继续刷消息。要继续时，提交补充材料或重新发起即可。",
            dedupe_key=f"run-stopped:{case.id}",
        )
        db.refresh(case)
        return case_detail(db, case)


@router.post("/{case_id}/archive")
def archive_case(case_id: str) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        if case.status != "approved":
            raise HTTPException(status_code=409, detail="审查通过后才能归档")
        case.status = "archived"
        case.lifecycle_stage = "归档反思"
        case.updated_at = now_iso()
        db.add(case)
        db.commit()
        propose_candidate(db, case.id)
        notify_user(
            db,
            case.id,
            "案件已归档。从这件案子里整理出的策略仍是候选，需要你在审核台确认后才会变成已验证。",
            dedupe_key=f"archived:{case.id}",
        )
        write_audit(db, case_id=case.id, actor="user", action="case_archived", payload={})
        db.refresh(case)
        return case_detail(db, case)
