import asyncio
import shutil
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import delete
from sqlmodel import select

from app.audit import write_audit
from app.clock import now, now_iso
from app.config import BACKEND_ROOT
from app.db import session as open_session
from app.law_kb import REGION_CODES, normalize_region_code
from app.message_bus import notify_user
from app.models import (
    ActionItem,
    AgentDefinition,
    AgentMemory,
    AgentTask,
    AuditLog,
    BotRoutine,
    BotGroup,
    Case,
    CaseParty,
    DomainEvent,
    Evidence,
    FactNode,
    HearingDrill,
    LawyerReviewHistory,
    LegalCitation,
    LegalDeadline,
    LegalElement,
    Message,
    StrategyRule,
)
from app.models_artifacts import ArtifactVersion
from app.models_computers import BotComputer, BotComputerJob
from app.models_connectors import (
    ConnectorApproval,
    ConnectorAssignment,
    ConnectorCredential,
    ConnectorInvocation,
    ConnectorOAuthState,
    ConnectorServer,
    ConnectorTool,
)
from app.models_notifications import NotificationDelivery
from app.models_pairing import DevicePairingChallenge, PairedDevice
from app.models_routine_runs import BotRoutineRun
from app.models_shared_bridge import BotSharedBridgeSession, BotSharedFileOperation
from app.practice_areas import area_for_case_type, get_area, is_valid_case_type, roles_for_area
from app.schemas import CaseAnalysisInputs, CaseCreate, CasePartyWrite, CaseRegionUpdate
from app.services.analytics import build_case_analytics
from app.services.litigation import stage_for_case
from app.services.case_service import case_detail, case_summary
from app.services.demo import attach_supplement, create_demo_case, list_demo_scenarios
from app.services.intake import ensure_intake, schedule_case_followup, schedule_user_workflow
from app.services.strategy import propose_candidate
from app.sse import close_case_streams

router = APIRouter(prefix="/api/cases", tags=["cases"])

def _case_or_404(db, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if case is None or case.status == "deleting":
        raise HTTPException(status_code=404, detail="案件不存在")
    return case


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return path != root
    except ValueError:
        return False


def _remove_case_uploads(case_id: str, storage_paths: list[str]) -> dict:
    """Remove case-owned upload files only; never follow paths outside uploads/."""
    uploads_root = (BACKEND_ROOT / "data" / "uploads").resolve()
    if Path(case_id).name != case_id or case_id in {".", ".."}:
        return {
            "recorded_paths_removed": 0,
            "upload_directory_removed": False,
            "outside_upload_paths_skipped": len(storage_paths),
            "cleanup_errors": 1,
        }

    case_folder = uploads_root / case_id
    case_folder_is_symlink = case_folder.is_symlink()
    try:
        resolved_case_folder = case_folder.resolve()
    except (OSError, RuntimeError):
        resolved_case_folder = case_folder
    safe_case_folder = (
        not case_folder_is_symlink
        and _is_within(resolved_case_folder, uploads_root)
        and resolved_case_folder.parent == uploads_root
        and resolved_case_folder.name == case_id
    )
    removed_paths = 0
    skipped_paths = 0
    cleanup_errors = 0
    seen: set[Path] = set()
    for raw_path in storage_paths:
        if not raw_path:
            continue
        try:
            resolved_path = Path(raw_path).resolve()
        except (OSError, RuntimeError):
            cleanup_errors += 1
            continue
        # Demo records can point to shared demo_data files; only delete uploads
        # under this exact case directory.
        if not safe_case_folder or not _is_within(resolved_path, resolved_case_folder):
            skipped_paths += 1
            continue
        if resolved_path in seen:
            continue
        seen.add(resolved_path)
        try:
            if resolved_path.is_file():
                resolved_path.unlink()
                removed_paths += 1
        except OSError:
            cleanup_errors += 1

    directory_removed = False
    try:
        if case_folder_is_symlink:
            # Remove the link itself, never its resolved target.
            if case_folder.parent.resolve() == uploads_root:
                case_folder.unlink()
                directory_removed = True
            else:
                cleanup_errors += 1
        elif safe_case_folder and resolved_case_folder.exists():
            if resolved_case_folder.is_dir():
                shutil.rmtree(resolved_case_folder)
            else:
                resolved_case_folder.unlink()
            directory_removed = True
        else:
            directory_removed = not case_folder.exists()
    except OSError:
        cleanup_errors += 1

    return {
        "recorded_paths_removed": removed_paths,
        "upload_directory_removed": directory_removed,
        "outside_upload_paths_skipped": skipped_paths,
        "cleanup_errors": cleanup_errors,
    }


async def _wait_for_case_routines(case_id: str, timeout_seconds: float = 110.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        with open_session() as db:
            running = db.exec(
                select(BotRoutine.id).where(
                    BotRoutine.case_id == case_id,
                    BotRoutine.run_claim_token.is_not(None),
                )
            ).first()
        if running is None:
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.25)


async def _wait_for_case_computer_jobs(case_id: str, timeout_seconds: float = 135.0) -> bool:
    """Wait until every queued/running sandbox command has released its runtime."""
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        with open_session() as db:
            active = db.exec(
                select(BotComputerJob.id).where(
                    BotComputerJob.case_id == case_id,
                    BotComputerJob.status.in_(("queued", "running")),
                )
            ).first()
        if active is None:
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.25)


def _destroy_case_computers(case_id: str) -> int:
    """Destroy host runtimes first; the case's durable records are deleted later."""
    # Import lazily so the cases router does not eagerly initialize the command
    # executor or its runtime when the computer feature is not used.
    from app.routers.bot_computers import _RUNTIME

    with open_session() as db:
        rows = db.exec(select(BotComputer).where(BotComputer.case_id == case_id)).all()
        destroyed = 0
        for row in rows:
            try:
                _RUNTIME.destroy(db, case_id, row.bot_slug)
            except Exception as exc:
                # Do not erase the owning case or the runtime record when the
                # isolation driver cannot confirm physical cleanup.
                raise RuntimeError(f"{row.bot_slug}: {type(exc).__name__}") from exc
            destroyed += 1
        return destroyed


def _revoke_case_connector_credentials(case_id: str) -> list[dict[str, str]]:
    """Ask configured OAuth providers to revoke grants, recording sanitized outcomes."""
    from app.services.connectors_runtime import ConnectorRuntimeError, revoke_oauth

    outcomes: list[dict[str, str]] = []
    with open_session() as db:
        servers = db.exec(select(ConnectorServer).where(ConnectorServer.case_id == case_id)).all()
        for server in servers:
            credential = db.exec(
                select(ConnectorCredential).where(
                    ConnectorCredential.case_id == case_id,
                    ConnectorCredential.server_id == server.id,
                )
            ).first()
            if credential is None:
                continue
            if credential.revoked_at:
                status = "already_revoked"
                error_code = ""
            elif not server.revocation_endpoint:
                status = "provider_revocation_unsupported"
                error_code = ""
            else:
                try:
                    revoke_oauth(db, case_id, server.id)
                    status = "revoked"
                    error_code = ""
                except ConnectorRuntimeError as exc:
                    # Preserve the case and encrypted credential so the owner
                    # can retry revocation; return only the stable error code.
                    status = "provider_revocation_failed"
                    error_code = exc.code
                except Exception as exc:  # provider/network failures must not leak secrets
                    status = "provider_revocation_failed"
                    error_code = type(exc).__name__
            outcomes.append({"server_id": server.id, "status": status, "error_code": error_code})
    return outcomes


def _detach_case_from_pairing(case_id: str, stamp: str) -> dict[str, int]:
    """Remove deleted-case grants and revoke devices left with no case access."""
    devices_updated = 0
    devices_revoked = 0
    challenges_deleted = 0
    with open_session() as db:
        devices = db.exec(select(PairedDevice)).all()
        for device in devices:
            case_ids = list(device.case_ids or [])
            if case_id not in case_ids:
                continue
            remaining = [bound_case_id for bound_case_id in case_ids if bound_case_id != case_id]
            device.case_ids = remaining
            if not remaining and device.revoked_at is None:
                device.revoked_at = stamp
                device.token_hash = None
                device.refresh_token_hash = None
                device.token_expires_at = None
                device.refresh_expires_at = None
                devices_revoked += 1
            db.add(device)
            devices_updated += 1

        challenges = db.exec(select(DevicePairingChallenge)).all()
        for challenge in challenges:
            case_ids = list(challenge.case_ids or [])
            if case_id not in case_ids:
                continue
            remaining = [bound_case_id for bound_case_id in case_ids if bound_case_id != case_id]
            if remaining:
                challenge.case_ids = remaining
                db.add(challenge)
            else:
                db.delete(challenge)
                challenges_deleted += 1
        db.commit()
    return {
        "devices_updated": devices_updated,
        "devices_revoked": devices_revoked,
        "challenges_deleted": challenges_deleted,
    }


def _invalidate_case_shared_bridges(db, case_id: str, stamp: str) -> dict[str, int]:
    """Revoke browser bridge tokens and cancel queued work as deletion starts."""
    sessions = db.exec(
        select(BotSharedBridgeSession).where(BotSharedBridgeSession.case_id == case_id)
    ).all()
    operations = db.exec(
        select(BotSharedFileOperation).where(BotSharedFileOperation.case_id == case_id)
    ).all()
    cancelled = 0
    for operation in operations:
        if operation.status in {"pending", "leased"}:
            operation.status = "cancelled"
            operation.error = "case_deleted"
            operation.completed_at = stamp
            operation.lease_expires_at = None
            cancelled += 1
        # Queued writes and completed reads can both hold file bytes. Scrub
        # every operation payload now, even if a later cleanup step makes
        # case deletion retryable.
        operation.content_base64 = None
        operation.result_json = None
        db.add(operation)
    for bridge_session in sessions:
        bridge_session.token_hash = None
        bridge_session.write_enabled = False
        bridge_session.disconnected_at = stamp
        bridge_session.lease_expires_at = stamp
        db.add(bridge_session)
    return {
        "bridge_sessions_invalidated": len(sessions),
        "operations_cancelled": cancelled,
    }


@router.get("")
def list_cases() -> list[dict]:
    with open_session() as db:
        rows = db.exec(select(Case).order_by(Case.updated_at.desc())).all()
        return [case_summary(db, row) for row in rows]


@router.post("")
def create_case(body: CaseCreate) -> dict:
    requested_area = get_area(body.practice_area)
    if body.practice_area and requested_area is None:
        raise HTTPException(status_code=400, detail="不支持的业务领域")
    case_type = (body.case_type or (requested_area.default_case_type if requested_area else "wage_arrears")).strip()
    if not is_valid_case_type(case_type):
        raise HTTPException(status_code=400, detail=f"不支持的案件类型：{case_type}")
    area = area_for_case_type(case_type)
    if requested_area and requested_area.slug != area.slug:
        raise HTTPException(status_code=400, detail="案件类型与业务领域不匹配")
    roles = roles_for_area(area.slug)
    party_role = body.party_role or roles[0]
    if party_role not in roles:
        raise HTTPException(status_code=400, detail="我方立场与业务领域不匹配")
    region_code = (body.region_code or "UNSET").strip().upper()
    if region_code not in REGION_CODES:
        raise HTTPException(status_code=400, detail=f"不支持的案件地点代码：{body.region_code}")
    with open_session() as db:
        case = Case(
            id=str(uuid4()),
            title=body.title.strip(),
            case_type=case_type,
            practice_area=area.slug,
            party_role=party_role,
            dispute_tags=list(dict.fromkeys(tag.strip()[:60] for tag in body.dispute_tags if tag.strip())),
            region_code=region_code,
            status="intake",
            lifecycle_stage="接受委托",
            summary=body.summary.strip(),
            origin="manual",
            created_at=now_iso(),
            updated_at=now_iso(),
        )
        case.procedural_stage = stage_for_case(case)
        db.add(case)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="case_created",
            payload={"title": case.title, "case_type": case_type, "region_code": region_code},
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


@router.patch("/{case_id}/region")
def update_case_region(case_id: str, body: CaseRegionUpdate) -> dict:
    region_code = (body.region_code or "UNSET").strip().upper()
    if region_code not in REGION_CODES:
        raise HTTPException(status_code=400, detail=f"不支持的案件地点代码：{body.region_code}")
    with open_session() as db:
        case = _case_or_404(db, case_id)
        previous = normalize_region_code(case.region_code)
        if previous == region_code:
            return case_summary(db, case)
        tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
        active = [
            task
            for task in tasks
            if task.task_kind != "group_reply" and task.status in {"queued", "running", "waiting_dep"}
        ]
        if active:
            raise HTTPException(status_code=409, detail="本案仍有分析任务运行；请先等待或停止任务，再更改案件地点")
        suspended_group_replies = [
            task
            for task in tasks
            if task.task_kind == "group_reply" and task.status in {"queued", "running", "waiting_dep"}
        ]
        for task in suspended_group_replies:
            task.status = "suspended"
            task.updated_at = now_iso()
            db.add(task)
        citations = db.exec(select(LegalCitation).where(LegalCitation.case_id == case_id)).all()
        had_prior_work = bool(
            citations
            or case.plan_markdown
            or case.application_markdown
            or any(task.task_kind != "group_reply" for task in tasks)
        )
        case.region_code = region_code
        if had_prior_work:
            for citation in citations:
                citation.needs_verification = True
                if "地点已变更" not in (citation.conclusion or ""):
                    citation.conclusion = f"[案件地点已变更，待重新检索] {citation.conclusion}".strip()
                db.add(citation)
            case.plan_markdown = None
            case.application_markdown = None
            case.status = "intake"
            case.lifecycle_stage = "案件地点已变更，等待重新分析"
            case.halted = False
            case.region_reanalysis_required = True
        case.updated_at = now_iso()
        db.add(case)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="case_region_updated",
            payload={
                "old_region_code": previous,
                "region_code": region_code,
                "requires_reanalysis": had_prior_work,
                "invalidated_citation_count": len(citations) if had_prior_work else 0,
                "suspended_group_reply_count": len(suspended_group_replies),
            },
            commit=False,
        )
        db.commit()
        db.refresh(case)
        return case_summary(db, case)


@router.delete("/{case_id}")
async def delete_case(case_id: str, request: Request) -> dict:
    """Permanently erase a case and its private records; no deletion audit is retained."""
    stamp = now_iso()
    stale_claim_before = (now() - timedelta(minutes=10)).isoformat(timespec="microseconds")
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        case.halted = True
        case.status = "deleting"
        case.updated_at = stamp
        db.add(case)

        tasks = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
        for task in tasks:
            if task.status in {"queued", "waiting_dep", "running"}:
                task.status = "suspended"
                task.updated_at = stamp
                db.add(task)

        routines = db.exec(select(BotRoutine).where(BotRoutine.case_id == case_id)).all()
        for routine in routines:
            routine.enabled = False
            routine.updated_at = stamp
            # A claim older than the normal LLM request timeout is abandoned. Its
            # former worker is fenced by the token check before it can publish.
            if routine.run_claim_token and (
                not routine.running_since or routine.running_since <= stale_claim_before
            ):
                routine.running_since = None
                routine.run_claim_token = None
            db.add(routine)
        bridge_cleanup = _invalidate_case_shared_bridges(db, case_id, stamp)
        db.commit()

    engine = request.app.state.engine
    close_case_streams(case_id)
    if not await engine.cancel_case_and_wait(case_id):
        raise HTTPException(status_code=409, detail="案件任务尚未停止；案件已暂停，请稍后重试删除")
    if not await _wait_for_case_routines(case_id):
        raise HTTPException(status_code=409, detail="自定义巡检尚未结束；案件已暂停，请稍后重试删除")
    if not await _wait_for_case_computer_jobs(case_id):
        raise HTTPException(status_code=409, detail="Bot 电脑仍有命令运行；案件已暂停，请等待命令结束后重试删除")

    try:
        destroyed_computers = await asyncio.to_thread(_destroy_case_computers, case_id)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "无法确认该案 Bot 隔离电脑已销毁；案件数据已保留，请检查容器或本机沙盒运行时后重试。",
                "runtime": str(exc),
            },
        ) from exc

    oauth_revocation = await asyncio.to_thread(_revoke_case_connector_credentials, case_id)
    failed_revocations = [row for row in oauth_revocation if row["status"] == "provider_revocation_failed"]
    if failed_revocations:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "OAuth 提供方未确认撤销；案卷数据库、连接器凭证和上传原件均保留，请检查提供方后重试删除。",
                "oauth_provider_revocation": failed_revocations,
            },
        )
    pairing_cleanup = _detach_case_from_pairing(case_id, stamp)

    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        evidence_rows = db.exec(select(Evidence).where(Evidence.case_id == case_id)).all()
        storage_paths = [row.storage_path for row in evidence_rows if row.storage_path]
        storage_cleanup = _remove_case_uploads(case_id, storage_paths)
        if storage_cleanup["cleanup_errors"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "案卷数据库尚未清除，但部分本机原件无法删除。请关闭占用文件的程序或检查权限后重试。",
                    "storage_cleanup": storage_cleanup,
                },
            )
        deletion_targets = [
            ("notification_deliveries", delete(NotificationDelivery).where(NotificationDelivery.case_id == case_id)),
            ("messages", delete(Message).where(Message.case_id == case_id)),
            ("actions", delete(ActionItem).where(ActionItem.case_id == case_id)),
            ("evidence", delete(Evidence).where(Evidence.case_id == case_id)),
            ("legal_elements", delete(LegalElement).where(LegalElement.case_id == case_id)),
            ("legal_deadlines", delete(LegalDeadline).where(LegalDeadline.case_id == case_id)),
            ("case_parties", delete(CaseParty).where(CaseParty.case_id == case_id)),
            ("facts", delete(FactNode).where(FactNode.case_id == case_id)),
            ("legal_citations", delete(LegalCitation).where(LegalCitation.case_id == case_id)),
            ("agent_tasks", delete(AgentTask).where(AgentTask.case_id == case_id)),
            ("agent_memories", delete(AgentMemory).where(AgentMemory.case_id == case_id)),
            ("audit_logs", delete(AuditLog).where(AuditLog.case_id == case_id)),
            ("domain_events", delete(DomainEvent).where(DomainEvent.case_id == case_id)),
            ("agent_definitions", delete(AgentDefinition).where(AgentDefinition.case_id == case_id)),
            ("bot_routines", delete(BotRoutine).where(BotRoutine.case_id == case_id)),
            ("bot_routine_runs", delete(BotRoutineRun).where(BotRoutineRun.case_id == case_id)),
            ("bot_computer_jobs", delete(BotComputerJob).where(BotComputerJob.case_id == case_id)),
            ("bot_computers", delete(BotComputer).where(BotComputer.case_id == case_id)),
            ("connector_oauth_states", delete(ConnectorOAuthState).where(ConnectorOAuthState.case_id == case_id)),
            ("connector_credentials", delete(ConnectorCredential).where(ConnectorCredential.case_id == case_id)),
            ("connector_approvals", delete(ConnectorApproval).where(ConnectorApproval.case_id == case_id)),
            ("connector_invocations", delete(ConnectorInvocation).where(ConnectorInvocation.case_id == case_id)),
            ("connector_assignments", delete(ConnectorAssignment).where(ConnectorAssignment.case_id == case_id)),
            ("connector_tools", delete(ConnectorTool).where(ConnectorTool.case_id == case_id)),
            ("connector_servers", delete(ConnectorServer).where(ConnectorServer.case_id == case_id)),
            ("shared_file_operations", delete(BotSharedFileOperation).where(BotSharedFileOperation.case_id == case_id)),
            ("shared_bridge_sessions", delete(BotSharedBridgeSession).where(BotSharedBridgeSession.case_id == case_id)),
            ("artifact_versions", delete(ArtifactVersion).where(ArtifactVersion.case_id == case_id)),
            ("bot_groups", delete(BotGroup).where(BotGroup.case_id == case_id)),
            ("hearing_drills", delete(HearingDrill).where(HearingDrill.case_id == case_id)),
            ("lawyer_review_history", delete(LawyerReviewHistory).where(LawyerReviewHistory.case_id == case_id)),
            ("strategy_rules", delete(StrategyRule).where(StrategyRule.source_case_id == case_id)),
        ]
        deleted_records: dict[str, int] = {}
        for name, statement in deletion_targets:
            result = db.exec(statement)
            deleted_records[name] = max(0, int(result.rowcount or 0))
        case_result = db.exec(delete(Case).where(Case.id == case_id))
        deleted_records["cases"] = max(0, int(case_result.rowcount or 0))
        db.commit()

    close_case_streams(case_id)
    return {
        "deleted": True,
        "case_id": case_id,
        "deleted_records": deleted_records,
        "storage_cleanup": storage_cleanup,
        "bot_computers_destroyed": destroyed_computers,
        "pairing_cleanup": pairing_cleanup,
        "shared_folder_bridge_cleanup": bridge_cleanup,
        "oauth_provider_revocation": oauth_revocation,
        "audit_policy": {
            "case_audit_rows_deleted": deleted_records["audit_logs"],
            "deletion_record_retained": False,
            "explanation": "本机单用户案件删除会一并删除该案审计行和事件日志；因案件已彻底清除，不保留可关联回该案的删除审计记录。",
        },
    }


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
        was_region_reanalysis = bool(case.region_reanalysis_required)
        if was_region_reanalysis:
            scheduled = schedule_user_workflow(db, case, request.app.state.engine.enqueue_task)
            if scheduled is None:
                raise HTTPException(status_code=409, detail="本案仍有分析任务运行；请等待任务结束后再启动地点变更后的重新分析")
        else:
            ensure_intake(db, case.id, request.app.state.engine.enqueue_task)
        write_audit(
            db,
            case_id=case.id,
            actor="user",
            action="analysis_started",
            payload={
                "evidence_count": len(parsed_rows),
                "region_code": case.region_code,
                "after_region_change": was_region_reanalysis,
            },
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
        if case.region_reanalysis_required:
            evidence_rows = db.exec(select(Evidence).where(Evidence.case_id == case.id)).all()
            if not any((row.raw_text or "").strip() for row in evidence_rows):
                raise HTTPException(status_code=400, detail="请先上传至少一份可提取文本的证据材料")
            if schedule_user_workflow(db, case, request.app.state.engine.enqueue_task) is None:
                raise HTTPException(status_code=409, detail="本案仍有分析任务运行；等待结束后再启动地点变更后的重新分析")
        elif not case.halted:
            raise HTTPException(status_code=409, detail="本案当前没有已停止的运行")
        elif case.status == "intake":
            ensure_intake(db, case.id, request.app.state.engine.enqueue_task)
        elif schedule_user_workflow(db, case, request.app.state.engine.enqueue_task) is None:
            raise HTTPException(status_code=409, detail="本案仍有分析任务运行；等待结束后再恢复")
        db.refresh(case)
        return case_detail(db, case)


@router.post("/{case_id}/parties")
def add_case_party(case_id: str, body: CasePartyWrite) -> dict:
    with open_session() as db:
        _case_or_404(db, case_id)
        name = body.name.strip()
        role_label = body.role_label.strip()
        if not name or not role_label:
            raise HTTPException(status_code=422, detail="名称与角色不能为空")
        ids = sorted(set(body.evidence_ids))
        if ids and len(db.exec(select(Evidence.id).where(Evidence.case_id == case_id, Evidence.id.in_(ids))).all()) != len(ids):
            raise HTTPException(status_code=422, detail="主体引用了不存在或不属于本案的证据")
        row = CaseParty(
            id=str(uuid4()), case_id=case_id, name=name, role_label=role_label,
            entity_type=body.entity_type, contact=body.contact.strip(), evidence_ids=ids,
        )
        db.add(row)
        write_audit(db, case_id=case_id, actor="user", action="case_party_created", payload={"party_id": row.id}, commit=False)
        db.commit()
        return row.model_dump()


@router.put("/{case_id}/analytics/inputs")
def save_case_analysis_inputs(case_id: str, body: CaseAnalysisInputs) -> dict:
    with open_session() as db:
        case = _case_or_404(db, case_id)
        case.analysis_inputs = body.model_dump(mode="json", exclude_none=True)
        db.add(case)
        write_audit(db, case_id=case_id, actor="user", action="case_analysis_inputs_updated",
                    payload={"fields": sorted(case.analysis_inputs)}, commit=False)
        db.commit()
        return build_case_analytics(db, case_id)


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
        workflow_queued = schedule_case_followup(db, case, request.app.state.engine.enqueue_task)
        db.refresh(case)
        result = case_detail(db, case)
        if case.region_reanalysis_required:
            message = (
                "补充材料已保存，地点变更后的完整法规复核已排队。复核期间请查看案件进度。"
                if workflow_queued
                else "补充材料已保存，但本案仍有活动任务，暂未排入新的地点复核。请等待任务结束；若地点重检仍待处理，请点击“重新启动团队分析”。"
            )
            notify_user(
                db,
                case.id,
                message,
                dedupe_key=f"demo-supplement-region-reanalysis:{case.id}:{','.join(row.id for row in saved)}",
            )
            result.update(
                {
                    "workflow_queued": workflow_queued,
                    "region_reanalysis_status": "queued" if workflow_queued else "waiting_for_active_tasks",
                    "next_action": "查看本案进度" if workflow_queued else "等待活动任务结束；若仍待重检，重新启动团队分析",
                    "message": message,
                }
            )
        return result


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
