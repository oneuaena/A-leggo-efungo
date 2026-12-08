"""Database tables for case- and Bot-scoped MCP connector runtime state.

Import this module before ``SQLModel.metadata.create_all``. Secrets are never
stored in these tables as plaintext; token and short-lived PKCE material are
Fernet ciphertext in ``connectors_runtime``.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import Column, JSON, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.clock import now_iso


def _json_list() -> list:
    return []


def _json_object() -> dict:
    return {}


class ConnectorServer(SQLModel, table=True):
    """An explicitly registered MCP server for one case."""

    __tablename__ = "connector_server"
    __table_args__ = (UniqueConstraint("case_id", "name", name="uq_connector_server_case_name"),)

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    name: str
    transport: str = Field(default="streamable_http", index=True)
    endpoint: str
    stdio_command: Optional[str] = None
    stdio_case_view: bool = False
    stdio_args_ciphertext: Optional[str] = None
    stdio_env_names: list = Field(default_factory=_json_list, sa_column=Column(JSON, nullable=True))
    active: bool = Field(default=True, index=True)
    request_timeout_seconds: int = 15
    oauth_enabled: bool = Field(default=False)
    authorization_endpoint: Optional[str] = None
    token_endpoint: Optional[str] = None
    revocation_endpoint: Optional[str] = None
    client_id: Optional[str] = None
    client_id_env: Optional[str] = None
    client_secret_env: Optional[str] = None
    client_auth_method: str = "client_secret_basic"
    oauth_scopes: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    created_at: str = Field(default_factory=now_iso, index=True)
    updated_at: str = Field(default_factory=now_iso)


class ConnectorTool(SQLModel, table=True):
    """Last successfully discovered tool definition from a registered server."""

    __tablename__ = "connector_tool"
    __table_args__ = (UniqueConstraint("server_id", "name", name="uq_connector_tool_server_name"),)

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    server_id: str = Field(index=True)
    name: str
    description: str = ""
    input_schema: dict = Field(default_factory=_json_object, sa_column=Column(JSON))
    requires_write_approval: bool = False
    discovered_at: str = Field(default_factory=now_iso, index=True)


class ConnectorAssignment(SQLModel, table=True):
    """Explicit per-case, per-Bot permission for one server tool."""

    __tablename__ = "connector_assignment"
    __table_args__ = (
        UniqueConstraint(
            "case_id", "bot_slug", "server_id", "tool_name", name="uq_connector_assignment_scope"
        ),
    )

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    server_id: str = Field(index=True)
    tool_name: str
    scope: str = Field(default="read", index=True)
    enabled: bool = Field(default=True, index=True)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class ConnectorApproval(SQLModel, table=True):
    """One-time approval for a write-scoped tool call.

    Arguments are encrypted at rest because they may contain case data.
    """

    __tablename__ = "connector_approval"

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    server_id: str = Field(index=True)
    tool_name: str
    arguments_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(default="pending", index=True)
    created_at: str = Field(default_factory=now_iso, index=True)
    expires_at: str = Field(index=True)
    decided_at: Optional[str] = None
    decided_by: Optional[str] = None


class ConnectorCredential(SQLModel, table=True):
    """Encrypted OAuth credential pair, scoped to a case and connector."""

    __tablename__ = "connector_credential"
    __table_args__ = (UniqueConstraint("case_id", "server_id", name="uq_connector_credential_case_server"),)

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    server_id: str = Field(index=True)
    access_token_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    refresh_token_ciphertext: Optional[str] = Field(default=None, sa_column=Column(Text))
    token_type: str = "Bearer"
    scopes: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    expires_at: Optional[str] = Field(default=None, index=True)
    revoked_at: Optional[str] = Field(default=None, index=True)
    updated_at: str = Field(default_factory=now_iso)


class ConnectorOAuthState(SQLModel, table=True):
    """Hashed, expiring, one-use OAuth state plus encrypted PKCE verifier."""

    __tablename__ = "connector_oauth_state"

    state_hash: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    server_id: str = Field(index=True)
    verifier_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    redirect_uri: str
    created_at: str = Field(default_factory=now_iso, index=True)
    expires_at: str = Field(index=True)
    used_at: Optional[str] = Field(default=None, index=True)


class ConnectorInvocation(SQLModel, table=True):
    """Secret-free operational record for connector calls and failures."""

    __tablename__ = "connector_invocation"

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    server_id: str = Field(index=True)
    tool_name: str
    status: str = Field(index=True)
    error_code: Optional[str] = None
    duration_ms: int = 0
    created_at: str = Field(default_factory=now_iso, index=True)
