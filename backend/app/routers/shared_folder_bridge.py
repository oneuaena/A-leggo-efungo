"""Owner-local browser bridge for a user-selected shared-folder handle."""

from __future__ import annotations

import json
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.db import session as open_session
from app.routers.bot_computers import _scope_or_404
from app.services.shared_folder_bridge import (
    MAX_BRIDGE_PATH_BYTES,
    MAX_BRIDGE_BASE64_BYTES,
    MAX_BRIDGE_RESULT_BYTES,
    BRIDGE_OPERATION_TIMEOUT_SECONDS,
    MAX_BOT_OPERATION_WAIT_SECONDS,
    SharedBridgeError,
    complete_operation,
    connect_bridge,
    disconnect_bridge,
    enqueue_operation,
    get_operation,
    heartbeat_bridge,
    poll_next_operation,
)

router = APIRouter(tags=["shared-folder-bridge"])
MAX_CONNECT_BODY_BYTES = 4096
MAX_OPERATION_BODY_BYTES = MAX_BRIDGE_BASE64_BYTES + 8192
MAX_COMPLETION_BODY_BYTES = MAX_BRIDGE_RESULT_BYTES + 8192
ModelT = TypeVar("ModelT", bound=BaseModel)


class BridgeConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Writing remains disabled unless the local owner explicitly enables it.
    write_enabled: StrictBool = False


class SharedOperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["list", "read", "write"]
    path: str = Field(default="", max_length=MAX_BRIDGE_PATH_BYTES)
    content_base64: str | None = Field(default=None, max_length=MAX_BRIDGE_BASE64_BYTES + 4)
    timeout_seconds: int = Field(default=BRIDGE_OPERATION_TIMEOUT_SECONDS, ge=1, le=MAX_BOT_OPERATION_WAIT_SECONDS)


class SharedOperationCompletion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: StrictBool
    result: dict[str, Any] | None = None
    error: str | None = Field(default=None, max_length=512)


async def _limited_json(request: Request, model: type[ModelT], limit: int) -> ModelT:
    """Read a small JSON body without allowing unbounded request buffering."""
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > limit:
                raise HTTPException(status_code=413, detail="共享目录请求超出大小限制。")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Content-Length 无效。") from exc
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail="共享目录请求超出大小限制。")
        body.extend(chunk)
    try:
        payload = json.loads(body) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="请求必须是有效 JSON。") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="请求 JSON 顶层必须是对象。")
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        # Avoid echoing possibly sensitive request values in validation details.
        raise HTTPException(status_code=422, detail="共享目录请求字段无效。") from exc


def _bearer_token(authorization: str | None) -> str:
    scheme, separator, token = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not token or token.strip() != token:
        raise HTTPException(status_code=401, detail={"code": "bridge_unauthorized", "message": "需要有效的共享目录会话令牌。"})
    return token


def _http_error(exc: SharedBridgeError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message})


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/connect")
async def connect_shared_folder(case_id: str, bot_slug: str, request: Request) -> dict[str, Any]:
    body = await _limited_json(request, BridgeConnectRequest, MAX_CONNECT_BODY_BYTES)
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            # The root folder handle stays in the browser; no path/handle is accepted here.
            return connect_bridge(db, case_id, bot_slug, write_enabled=body.write_enabled)
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/disconnect")
def disconnect_shared_folder(
    case_id: str,
    bot_slug: str,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    token = _bearer_token(authorization)
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return disconnect_bridge(db, case_id, bot_slug, token)
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/heartbeat")
def shared_folder_heartbeat(
    case_id: str,
    bot_slug: str,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    token = _bearer_token(authorization)
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return heartbeat_bridge(db, case_id, bot_slug, token)
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/operations")
async def request_shared_operation(case_id: str, bot_slug: str, request: Request) -> dict[str, Any]:
    body = await _limited_json(request, SharedOperationRequest, MAX_OPERATION_BODY_BYTES)
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return enqueue_operation(
                db,
                case_id,
                bot_slug,
                body.operation,
                body.path,
                content_base64=body.content_base64,
                timeout_seconds=body.timeout_seconds,
            )
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/operations/next")
def next_shared_operation(
    case_id: str,
    bot_slug: str,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    token = _bearer_token(authorization)
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return {"operation": poll_next_operation(db, case_id, bot_slug, token)}
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc


@router.get("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/operations/{operation_id}")
def read_shared_operation(case_id: str, bot_slug: str, operation_id: str) -> dict[str, Any]:
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return get_operation(db, case_id, bot_slug, operation_id)
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc


@router.post("/api/cases/{case_id}/bots/{bot_slug}/computer/shared/operations/{operation_id}/complete")
async def finish_shared_operation(
    case_id: str,
    bot_slug: str,
    operation_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    body = await _limited_json(request, SharedOperationCompletion, MAX_COMPLETION_BODY_BYTES)
    token = _bearer_token(authorization)
    with open_session() as db:
        _scope_or_404(db, case_id, bot_slug)
        try:
            return complete_operation(
                db,
                case_id,
                bot_slug,
                token,
                operation_id,
                ok=body.ok,
                result=body.result,
                error=body.error,
            )
        except SharedBridgeError as exc:
            raise _http_error(exc) from exc
