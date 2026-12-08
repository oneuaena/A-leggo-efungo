"""Persistence for per-case, per-Bot computer workspaces.

Kept in a separate module so the computer runtime can be integrated without
coupling its lifecycle fields to the general agent roster model.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

from app.clock import now_iso


class BotComputer(SQLModel, table=True):
    """One isolated computer allocation for a single case and Bot slug."""

    __tablename__ = "botcomputer"
    __table_args__ = (UniqueConstraint("case_id", "bot_slug", name="uq_botcomputer_case_bot"),)

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    driver: str = Field(default="unselected", index=True)
    runtime_mode: str = Field(default="unavailable")
    status: str = Field(default="stopped", index=True)
    tools_enabled: bool = Field(default=False, index=True)
    desktop_control: str = "bot"
    generation: int = Field(default=1)
    workspace_initialized: bool = Field(default=False)
    container_name: Optional[str] = None
    volume_name: Optional[str] = None
    image: Optional[str] = None
    last_error: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso, index=True)


class BotComputerJob(SQLModel, table=True):
    """Bounded, resumable output record for one foreground command job."""

    __tablename__ = "botcomputerjob"

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    bot_slug: str = Field(index=True)
    status: str = Field(default="queued", index=True)
    argv_json: str
    stdout: str = ""
    stderr: str = ""
    exit_code: Optional[int] = None
    timed_out: bool = Field(default=False)
    quota_exceeded: bool = Field(default=False)
    output_truncated: bool = Field(default=False)
    error: Optional[str] = None
    created_at: str = Field(default_factory=now_iso, index=True)
    updated_at: str = Field(default_factory=now_iso, index=True)
