"""HTTP API for registering and controlling case-scoped MCP connectors."""

from __future__ import annotations

import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from app.db import session as open_session
from app.models import Case
from app.models_connectors import ConnectorApproval, ConnectorInvocation, ConnectorServer
from app.services import connectors_runtime as runtime

router = APIRouter(tags=["connectors"])


class OAuthConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: str | None = None
    client_id: str | None = None
    client_id_env: str | None = None
    client_secret_env: str | None = None
    scopes: list[str] = Field(default_factory=list)
    client_auth_method: Literal["client_secret_basic", "client_secret_post", "none"] = "client_secret_basic"


class ConnectorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    endpoint: str | None = None
    server_url: str | None = None
    transport: Literal["streamable_http", "stdio"] = "streamable_http"
    stdio_command: str | None = None
    stdio_case_view: bool = False
    stdio_args: list[str] = Field(default_factory=list)
    stdio_env_names: list[str] = Field(default_factory=list)
    request_timeout_seconds: int = Field(default=15, ge=1, le=60)
    scopes: list[str] = Field(default_factory=list)
    oauth: OAuthConfiguration | None = None


class ToolPermission(BaseModel):
    bot_slug: str
    scope: Literal["read", "write"]
    enabled: bool = True


class ToolCall(BaseModel):
    bot_slug: str
    arguments: dict = Field(default_factory=dict)


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "deny"]


class ApprovalByTool(BaseModel):
    approval_id: str


def _http_error(exc: runtime.ConnectorRuntimeError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message})


def _require_case(db, case_id: str) -> Case:
    row = db.get(Case, case_id)
    if row is None or row.status == "deleting":
        raise HTTPException(status_code=404, detail="案件不存在")
    return row


def _run(callable_, *args, **kwargs):
    try:
        return callable_(*args, **kwargs)
    except runtime.ConnectorRuntimeError as exc:
        raise _http_error(exc) from exc


@router.get("/api/cases/{case_id}/connectors")
def get_connectors(case_id: str, request: Request) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        runtime.expire_pending_approvals(db, case_id)
        if getattr(request.state, "paired_device_token", None):
            return _run(runtime.list_remote_connector_approvals, db, case_id)
        return _run(runtime.list_connectors, db, case_id)


@router.post("/api/cases/{case_id}/connectors")
def create_connector(case_id: str, body: ConnectorCreate, request: Request) -> dict:
    if body.stdio_case_view:
        from app.routers.device_pairing import _require_loopback_owner

        _require_loopback_owner(request)
    with open_session() as db:
        _require_case(db, case_id)
        data = body.model_dump(exclude_none=True)
        endpoint = data.pop("endpoint", None) or data.pop("server_url", None)
        data["endpoint"] = endpoint or ""
        scopes = data.pop("scopes", [])
        if data.get("oauth") and scopes and not data["oauth"].get("scopes"):
            data["oauth"]["scopes"] = scopes
        connector = _run(runtime.register_server, db, case_id, data)
        return runtime.connector_state(db, connector)


@router.post("/api/cases/{case_id}/connectors/{connector_id}/discover")
def discover_connector_tools(case_id: str, connector_id: str) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        tools = _run(runtime.discover_tools, db, case_id, connector_id)
        connector = db.get(ConnectorServer, connector_id)
        return {"connector": runtime.connector_state(db, connector), "tools": tools}


@router.post("/api/cases/{case_id}/connectors/{connector_id}/tools/{tool_name}/permissions")
def set_connector_tool_permission(case_id: str, connector_id: str, tool_name: str, body: ToolPermission) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        assignment = _run(
            runtime.set_tool_permission,
            db,
            case_id,
            connector_id,
            tool_name,
            body.bot_slug,
            body.scope,
            body.enabled,
        )
        return {"connector_id": connector_id, "tool_name": tool_name, "assignment": assignment}


@router.post("/api/cases/{case_id}/connectors/{connector_id}/tools/{tool_name}/call")
def call_connector_tool(case_id: str, connector_id: str, tool_name: str, body: ToolCall) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        return _run(runtime.call_tool, db, case_id, connector_id, body.bot_slug, tool_name, body.arguments)


@router.post("/api/cases/{case_id}/connectors/{connector_id}/tools/{tool_name}/approve")
def approve_connector_tool(case_id: str, connector_id: str, tool_name: str, body: ApprovalByTool) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        return _run(runtime.approve_write, db, case_id, connector_id, tool_name, body.approval_id)


@router.post("/api/cases/{case_id}/connectors/{connector_id}/tools/{tool_name}/reject")
def reject_connector_tool(case_id: str, connector_id: str, tool_name: str, body: ApprovalByTool) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        return _run(runtime.reject_write, db, case_id, connector_id, tool_name, body.approval_id)


@router.post("/api/cases/{case_id}/connectors/approvals/{approval_id}")
def decide_connector_approval(case_id: str, approval_id: str, body: ApprovalDecision) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        approval = db.get(ConnectorApproval, approval_id)
        if approval is None or approval.case_id != case_id:
            raise HTTPException(status_code=404, detail="待审批连接器操作不存在")
        if body.decision == "deny":
            return _run(runtime.reject_write, db, case_id, approval.server_id, approval.tool_name, approval_id)
        return _run(runtime.approve_write, db, case_id, approval.server_id, approval.tool_name, approval_id)


@router.post("/api/cases/{case_id}/connectors/{connector_id}/oauth/start")
def start_connector_oauth(case_id: str, connector_id: str, request: Request) -> dict:
    configured_redirect = os.environ.get("MCP_OAUTH_REDIRECT_URI", "").strip()
    redirect_uri = configured_redirect or str(request.url_for("connector_oauth_callback"))
    with open_session() as db:
        _require_case(db, case_id)
        return _run(runtime.oauth_start, db, case_id, connector_id, redirect_uri)


@router.get("/api/connectors/oauth/callback", name="connector_oauth_callback")
def connector_oauth_callback(state: str, code: str | None = None, error: str | None = None) -> dict:
    with open_session() as db:
        return _run(runtime.oauth_callback, db, state, code, error)


@router.post("/api/cases/{case_id}/connectors/{connector_id}/oauth/refresh")
def refresh_connector_oauth(case_id: str, connector_id: str) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        return _run(runtime.refresh_oauth, db, case_id, connector_id)


@router.post("/api/cases/{case_id}/connectors/{connector_id}/revoke")
def revoke_connector(case_id: str, connector_id: str) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        result = _run(runtime.revoke_oauth, db, case_id, connector_id)
        return {**result, "connector": runtime.connector_state(db, db.get(ConnectorServer, connector_id))}


@router.delete("/api/cases/{case_id}/connectors/{connector_id}")
def delete_connector(case_id: str, connector_id: str) -> dict:
    with open_session() as db:
        _require_case(db, case_id)
        return _run(runtime.remove_connector, db, case_id, connector_id)

