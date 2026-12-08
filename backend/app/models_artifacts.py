"""Append-only snapshots of the two case-backed legal draft documents.

The API intentionally has no update or delete operation for these rows. A later
edit is represented by a new row that names its parent version.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class ArtifactVersion(SQLModel, table=True):
    __tablename__ = "artifactversion"
    __table_args__ = (
        UniqueConstraint(
            "case_id",
            "document_kind",
            "version",
            name="uq_artifact_version_case_document_version",
        ),
    )

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    document_kind: str = Field(index=True)
    version: int
    content: str
    content_hash: str = Field(index=True)
    # Examples: efango_gate, case_snapshot, user_edit.
    source: str
    source_task_id: Optional[str] = Field(default=None, index=True)
    parent_version: Optional[int] = None
    # The application is local single-user; this records the actor label, not a
    # verified legal identity or authenticated account.
    author: str
    author_verified: bool = Field(default=False)
    created_at: str = Field(index=True)
