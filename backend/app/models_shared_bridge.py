"""Case+Bot-scoped browser shared-folder bridge state."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.clock import now_iso


class BotSharedBridgeSession(SQLModel, table=True):
    """One revocable browser bridge credential for a case and Bot pair."""

    __tablename__ = "bot_shared_bridge_session"
    __table_args__ = (
        UniqueConstraint("case_id", "bot_slug", name="uq_shared_bridge_case_bot"),
    )

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    token_hash: Optional[str] = Field(default=None, index=True)
    write_enabled: bool = Field(default=False, index=True)
    connected_at: str = Field(default_factory=now_iso, index=True)
    heartbeat_at: str = Field(default_factory=now_iso, index=True)
    lease_expires_at: str = Field(index=True)
    disconnected_at: Optional[str] = Field(default=None, index=True)


class BotSharedFileOperation(SQLModel, table=True):
    """A bounded request for the browser to access its selected folder handle."""

    __tablename__ = "bot_shared_file_operation"

    id: str = Field(primary_key=True)
    bridge_session_id: str = Field(foreign_key="bot_shared_bridge_session.id", index=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    operation: str = Field(index=True)
    path: str
    content_base64: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(default="pending", index=True)
    attempts: int = Field(default=0)
    created_at: str = Field(default_factory=now_iso, index=True)
    deadline_at: str = Field(index=True)
    lease_expires_at: Optional[str] = Field(default=None, index=True)
    completed_at: Optional[str] = Field(default=None, index=True)
    result_json: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
