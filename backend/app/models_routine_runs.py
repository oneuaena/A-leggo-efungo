"""Append-only execution records for case-scoped Bot routines."""

from __future__ import annotations

from typing import Optional

from sqlmodel import Field, SQLModel


class BotRoutineRun(SQLModel, table=True):
    """One fenced execution attempt, keyed by the worker claim token.

    No foreign key points at BotRoutine because users may delete a routine while
    its run history remains available from the case history view. Case deletion
    must explicitly erase these rows with the rest of the case data.
    """

    __tablename__ = "botroutinerun"

    execution_id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    routine_id: str = Field(index=True)
    routine_kind: str = Field(index=True)
    routine_title: Optional[str] = None
    trigger_type: str = Field(index=True)
    status: str = Field(default="running", index=True)
    outcome: Optional[str] = None
    started_at: str = Field(index=True)
    finished_at: Optional[str] = None
    output_summary: Optional[str] = None
    error_summary: Optional[str] = None
