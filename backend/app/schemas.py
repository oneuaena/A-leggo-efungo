"""Request bodies for the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CaseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: str = ""
    case_type: str = "wage_arrears"


class TextEvidenceCreate(BaseModel):
    filename: str = Field(default="补充说明.md", min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=5_242_880)
    auto_start: bool = False


class MockAnswerSubmit(BaseModel):
    answer: str = Field(min_length=1)


class MessageCreate(BaseModel):
    body: str = Field(min_length=1)
    agent_slug: str = "efango"


class StreamMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=12000)
    skill_slug: str | None = None


class ActionSubmit(BaseModel):
    note: str = ""


class BotCreate(BaseModel):
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    mandate: str = Field(min_length=1)
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_denylist: list[str] = Field(default_factory=list)


class StrategyCreate(BaseModel):
    title: str = Field(min_length=1)
    body: str = Field(min_length=1)
    source_case_id: str | None = None
