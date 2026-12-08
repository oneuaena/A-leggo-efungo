"""Case+Bot scoped computer lifecycle, file, execution, and output APIs."""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from app.audit import write_audit
from app.clock import now_iso
from app.db import session as open_session
from app.message_bus import emit
from app.models import AgentDefinition, Case
from app.models_computers import BotComputerJob
from app.services.bot_computer_runtime import (
    DESKTOP_TOOLS,
    MAX_OUTPUT_BYTES_PER_STREAM,
    BotComputerRuntime,
    ComputerRuntimeError,
    _normalize_timeout,
    normalize_relative_path,
    validate_argv,
)
from app.services.roster import resolve_definition


router = APIRouter(tags=["bot-computers"])
_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="bot-computer")
_JOB_LOCKS: dict[str, threading.RLock] = {}
_JOB_LOCKS_GUARD = threading.Lock()
_ACTIVE_JOB_IDS: set[str] = set()


class ExecutionRequest(BaseModel):
    argv: list[str] = Field(min_length=1, max_length=32)
    timeout_seconds: int | None = Field(default=None, ge=1, le=120)


class FileWriteRequest(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    content: str = Field(max_length=1_048_576)


class ToolAccessRequest(BaseModel):
    enabled: bool


class DesktopCallRequest(BaseModel):
    tool_name: str = Field(min_length=1, max_length=80)
    arguments: dict[str, Any]
    require_human: bool = False


def _status_event(event: dict[str, Any]) -> None:
    safe_event = {
        key: value
        for key, value in event.items()
        if key
        in {
            "case_id",
            "bot_slug",
            "action",
            "status",
            "driver",
            "runtime_mode",
            "generation",
            "occurred_at",
            "error",
            "executable",
            "exit_code",
            "timed_out",
            "quota_exceeded",
            "output_truncated",
            "duration_ms",
        }
    }
    with open_session() as db:
        write_audit(
            db,
            case_id=str(event["case_id"]),
            actor="user",
            action=f"bot_computer_{event.get('action', 'status')}",
            payload={key: value for key, value in safe_event.items() if key not in {"case_id", "occurred_at"}},
        )
        emit(
            db,
            case_id=str(event["case_id"]),
            event_type="bot_computer_status",
            payload=safe_event,
        )


_RUNTIME = BotComputerRuntime(event_callback=_status_event)


def _job_lock(job_id: str) -> threading.RLock:
    with _JOB_LOCKS_GUARD:
        return _JOB_LOCKS.setdefault(job_id, threading.RLock())


def _scope_or_404(db, case_id: str, bot_slug: str) -> AgentDefinition:
    case = db.get(Case, case_id)
    if case is None or case.status == "deleting":
        raise HTTPException(status_code=404, detail="案件不存在")
    definition = resolve_definition(db, case_id, bot_slug)
    if definition is None or definition.status != "active":
        raise HTTPException(status_code=404, detail="Bot 不属于当前案件或已停用")
    return definition


def _computer_state(db, case_id: str, bot_slug: str) -> dict[str, Any]:
    return _RUNTIME.status(db, case_id, bot_slug)


def _payload(row) -> dict[str, Any]:
    return _RUNTIME.state_payload(row, row.case_id, row.bot_slug)


def _job_payload(row: BotComputerJob) -> dict[str, Any]:
    try:
        command_name = json.loads(row.argv_json).get("executable", "")
    except (TypeError, json.JSONDecodeError):
        command_name = ""
    return {
        "id": row.id,
        "status": row.status,
        "command_name": command_name,
        "stdout_offset": len(row.stdout),
        "stderr_offset": len(row.stderr),
        "exit_code": row.exit_code,
        "timed_out": bool(row.timed_out),
        "quota_exceeded": bool(row.quota_exceeded),
        "output_truncated": bool(row.output_truncated),
        "error": row.error,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _append_job_output(job_id: str, stream: str, chunk: bytes) -> None:
    if stream not in {"stdout", "stderr"}:
        return
    with _job_lock(job_id):
        with open_session() as db:
            job = db.get(BotComputerJob, job_id)
            if job is None or job.status not in {"queued", "running"}:
                return
            old = getattr(job, stream).encode("utf-8")
            combined = old + chunk
            if len(combined) > MAX_OUTPUT_BYTES_PER_STREAM:
                combined = combined[-MAX_OUTPUT_BYTES_PER_STREAM:]
                job.output_truncated = True
            setattr(job, stream, combined.decode("utf-8", errors="replace"))
            job.updated_at = now_iso()
            db.add(job)
            db.commit()


def _set_job_status(
    job_id: str,
    *,
    status: str,
    exit_code: int | None = None,
    timed_out: bool = False,
    quota_exceeded: bool = False,
    output_truncated: bool = False,
    error: str | None = None,
) -> None:
    with _job_lock(job_id):
        with open_session() as db:
            row = db.get(BotComputerJob, job_id)
            if row is None:
                return
            row.status = status
            row.exit_code = exit_code
            row.timed_out = timed_out
            row.quota_exceeded = quota_exceeded
            row.output_truncated = row.output_truncated or output_truncated
            row.error = error[:600] if error else None
            row.updated_at = now_iso()
            db.add(row)
            db.commit()


def _run_job(job_id: str, case_id: str, bot_slug: str, argv: list[str], timeout_seconds: int) -> None:
    with _JOB_LOCKS_GUARD:
        _ACTIVE_JOB_IDS.add(job_id)
    try:
        with open_session() as db:
            _scope_or_404(db, case_id, bot_slug)
            job = db.get(BotComputerJob, job_id)
            if job is None:
                return
            job.status = "running"
            job.updated_at = now_iso()
            db.add(job)
            db.commit()
        with open_session() as db:
            result = _RUNTIME.exec(
                db,
                case_id,
                bot_slug,
                argv,
                timeout_seconds,
                output_callback=lambda stream, chunk: _append_job_output(job_id, stream, chunk),
            )
        _set_job_status(
            job_id,
            status="failed" if result.quota_exceeded else "timed_out" if result.timed_out else "completed",
            exit_code=result.exit_code,
            timed_out=result.timed_out,
            quota_exceeded=result.quota_exceeded,
            output_truncated=result.output_truncated,
            error=(
                "Bot 工作区容量或文件数达到上限，命令已停止；请检查并清理超限文件后重试。Bubblewrap 会保留上一次安全快照。"
                if result.quota_exceeded
                else None
            ),
        )
    except HTTPException as exc:
        _set_job_status(job_id, status="failed", error=str(exc.detail))
    except ComputerRuntimeError as exc:
        _set_job_status(job_id, status="failed", error=str(exc))
    except Exception as exc:  # process/DB failures must become visible job state
        _set_job_status(job_id, status="failed", error=f"命令任务失败：{type(exc).__name__}")
    finally:
        with _JOB_LOCKS_GUARD:
            _ACTIVE_JOB_IDS.discard(job_id)


def _require_job(db, case_id: str, bot_slug: str, job_id: str) -> BotComputerJob:
    row = db.get(BotComputerJob, job_id)
    if row is None or row.case_id != case_id or row.bot_slug != bot_slug:
        raise HTTPException(status_code=404, detail="命令任务不存在")
    return row


def _raise_http(exc: ComputerRuntimeError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer")
def get_bot_computer(case_id: str, bot_slug: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        computer = _computer_state(db, case_id, bot_slug)
        files: list[dict[str, Any]] = []
        files_error: str | None = None
        if computer["status"] == "running":
            try:
                files = _RUNTIME.list_files(db, case_id, bot_slug, "")
            except ComputerRuntimeError as exc:
                files_error = str(exc)
        return {"computer": computer, "files": files, "files_error": files_error}


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/desktop/screenshot")
def get_bot_desktop_screenshot(case_id: str, bot_slug: str) -> Response:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            screenshot = _RUNTIME.desktop_screenshot(db, case_id, bot_slug)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        if not isinstance(screenshot, bytes) or not screenshot.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(status_code=502, detail="Bot 桌面运行时未返回有效 PNG 截图")
        return Response(
            content=screenshot,
            media_type="image/png",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )


class DesktopControlRequest(BaseModel):
    control: Literal["human", "bot"]


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/desktop/control")
def get_desktop_control(case_id: str, bot_slug: str) -> dict:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        row = _RUNTIME.get_row(db, case_id, bot_slug)
        return {"control": row.desktop_control if row else "bot"}


@router.put("/api/cases/{case_id}/bots/{bot_slug}/computer/desktop/control")
def set_desktop_control(case_id: str, bot_slug: str, body: DesktopControlRequest) -> dict:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return {"control": _RUNTIME.set_desktop_control(db, case_id, bot_slug, body.control)}
        except ComputerRuntimeError as exc:
            _raise_http(exc)


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/desktop/call")
def call_bot_desktop_tool(
    case_id: str, bot_slug: str, body: DesktopCallRequest
) -> Any:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        if body.tool_name not in DESKTOP_TOOLS:
            raise HTTPException(
                status_code=422,
                detail={"code": "desktop_tool_not_allowed", "message": "此桌面工具不在 CUA allowlist 中。"},
            )
        try:
            return _RUNTIME.desktop_call(db, case_id, bot_slug, body.tool_name, body.arguments,
                                         require_human=body.require_human)
        except ComputerRuntimeError as exc:
            _raise_http(exc)


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/start")
def start_bot_computer(case_id: str, bot_slug: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            row = _RUNTIME.start(db, case_id, bot_slug)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"computer": _payload(row)}


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/pause")
def pause_bot_computer(case_id: str, bot_slug: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            row = _RUNTIME.pause(db, case_id, bot_slug)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"computer": _payload(row)}


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/resume")
def resume_bot_computer(case_id: str, bot_slug: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            row = _RUNTIME.resume(db, case_id, bot_slug)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"computer": _payload(row)}


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/destroy")
def destroy_bot_computer(case_id: str, bot_slug: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            row = _RUNTIME.destroy(db, case_id, bot_slug)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"computer": _payload(row)}


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/tools")
def set_bot_computer_tools(case_id: str, bot_slug: str, body: ToolAccessRequest) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            row = _RUNTIME.set_tools_enabled(db, case_id, bot_slug, body.enabled)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"computer": _payload(row)}


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/exec")
def start_computer_execution(case_id: str, bot_slug: str, body: ExecutionRequest) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        computer = _RUNTIME.status(db, case_id, bot_slug)
        if computer["status"] != "running":
            raise HTTPException(status_code=409, detail="Bot 电脑必须处于运行状态才能执行命令")
        try:
            argv = validate_argv(body.argv)
            timeout = _normalize_timeout(body.timeout_seconds)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        job = BotComputerJob(
            id=str(uuid4()),
            case_id=case_id,
            bot_slug=bot_slug,
            status="queued",
            argv_json=json.dumps({"executable": argv[0], "argument_count": len(argv)}, ensure_ascii=False),
            created_at=now_iso(),
            updated_at=now_iso(),
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        _EXECUTOR.submit(_run_job, job.id, case_id, bot_slug, argv, timeout)
        return {
            "computer": computer,
            "job": {**_job_payload(job), "timeout_seconds": timeout},
        }


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/exec/{job_id}")
def get_computer_execution(case_id: str, bot_slug: str, job_id: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        return {"job": _job_payload(_require_job(db, case_id, bot_slug, job_id))}


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/exec/{job_id}/stream")
async def stream_computer_execution(
    case_id: str,
    bot_slug: str,
    job_id: str,
    stdout_offset: int = Query(default=0, ge=0),
    stderr_offset: int = Query(default=0, ge=0),
) -> StreamingResponse:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        _require_job(db, case_id, bot_slug, job_id)

    async def events():
        out_offset, err_offset = stdout_offset, stderr_offset
        while True:
            with open_session() as db:
                row = _require_job(db, case_id, bot_slug, job_id)
                new_stdout = row.stdout[out_offset:]
                new_stderr = row.stderr[err_offset:]
                out_offset = len(row.stdout)
                err_offset = len(row.stderr)
                payload = {
                    "job": _job_payload(row),
                    "stdout": new_stdout,
                    "stderr": new_stderr,
                    "stdout_offset": out_offset,
                    "stderr_offset": err_offset,
                }
                status = row.status
            yield f"event: update\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if status in {"completed", "timed_out", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.15)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/files")
def list_computer_files(
    case_id: str,
    bot_slug: str,
    path: str = Query(default="", max_length=512),
) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            normalized = normalize_relative_path(path, allow_empty=True)
            entries = _RUNTIME.list_files(db, case_id, bot_slug, normalized)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"path": normalized, "entries": entries}


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/files")
def write_computer_file(case_id: str, bot_slug: str, body: FileWriteRequest) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            path = normalize_relative_path(body.path)
            file = _RUNTIME.write_file(db, case_id, bot_slug, path, body.content)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"file": file}


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/files/{relative_path:path}")
def read_computer_file(case_id: str, bot_slug: str, relative_path: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            path = normalize_relative_path(relative_path)
            file = _RUNTIME.read_file(db, case_id, bot_slug, path)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"file": file}


@router.delete("/api/cases/{case_id}/bots/{bot_slug}/computer/files/{relative_path:path}")
def delete_computer_file(case_id: str, bot_slug: str, relative_path: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            path = normalize_relative_path(relative_path)
            _RUNTIME.delete_file(db, case_id, bot_slug, path)
        except ComputerRuntimeError as exc:
            _raise_http(exc)
        return {"deleted": path}
