"""Database tables for explicitly paired mobile devices.

Import this module before ``SQLModel.metadata.create_all`` so the tables are
registered. Pairing codes and access tokens are represented only by hashes.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import Column, Integer
from sqlalchemy.types import JSON
from sqlmodel import Field, SQLModel

from app.clock import now_iso


def _json_list() -> list[str]:
    return []


class DevicePairingChallenge(SQLModel, table=True):
    """One-use local-owner approval for binding a single device."""

    id: str = Field(primary_key=True)
    code_hash: str = Field(index=True, unique=True)
    case_ids: list[str] = Field(default_factory=_json_list, sa_column=Column(JSON))
    scopes: list[str] = Field(default_factory=_json_list, sa_column=Column(JSON))
    created_at: str = Field(default_factory=now_iso, index=True)
    expires_at: str = Field(index=True)
    consumed_at: Optional[str] = None


class PairedDevice(SQLModel, table=True):
    """A device bound to the cases and operations approved by its owner."""

    id: str = Field(primary_key=True)
    label: str
    case_ids: list[str] = Field(default_factory=_json_list, sa_column=Column(JSON))
    scopes: list[str] = Field(default_factory=_json_list, sa_column=Column(JSON))
    token_hash: Optional[str] = Field(default=None, index=True)
    token_expires_at: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    refresh_token_hash: Optional[str] = Field(default=None, index=True)
    refresh_expires_at: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    created_at: str = Field(default_factory=now_iso, index=True)
    last_seen_at: Optional[str] = Field(default=None, index=True)
    revoked_at: Optional[str] = Field(default=None, index=True)
