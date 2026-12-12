"""Request bodies for the HTTP API."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.practice_areas import PartyRole


class CaseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: str = ""
    case_type: str | None = None
    practice_area: str | None = None
    dispute_tags: list[str] = Field(default_factory=list, max_length=20)
    party_role: PartyRole | None = None
    region_code: str = "UNSET"


class CasePartyWrite(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    role_label: str = Field(min_length=1, max_length=80)
    entity_type: Literal["person", "organization", "agency", "unknown"] = "unknown"
    contact: str = Field(default="", max_length=500)
    evidence_ids: list[str] = Field(default_factory=list, max_length=50)


class CaseAnalysisInputs(BaseModel):
    awareness_date: date | None = None
    infringement_date: date | None = None
    decision_known_date: date | None = None
    reconsideration_required: bool | None = None
    detained_date: date | None = None
    court_accepted_date: date | None = None
    judgment_received_date: date | None = None
    principal: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=2)
    contractual_interest: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=2)
    contractual_penalty: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=2)


class CaseRegionUpdate(BaseModel):
    region_code: str = "UNSET"


EvidenceRole = Literal["own_material", "opponent_complaint", "opponent_defense", "counterclaim", "counter_evidence", "first_instance_judgment"]


class TextEvidenceCreate(BaseModel):
    filename: str = Field(default="补充说明.md", min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=5_242_880)
    auto_start: bool = False
    document_role: EvidenceRole = "own_material"


class MockAnswerSubmit(BaseModel):
    answer: str = Field(min_length=1)


class MessageCreate(BaseModel):
    body: str = Field(min_length=1)
    agent_slug: str = "efango"


class StreamMessageCreate(BaseModel):
    mode: Literal["model", "guide", "statute"] = "model"
    case_type: str | None = None
    party_role: PartyRole | None = None
    body: str = Field(min_length=1, max_length=12000)
    skill_slug: str | None = None
    region_code: str = "UNSET"


class ActionSubmit(BaseModel):
    note: str = ""


class BotCreate(BaseModel):
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    mandate: str = Field(min_length=1)
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_denylist: list[str] = Field(default_factory=list)


class BotGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    purpose: str = Field(default="", max_length=500)
    reply_mode: str = Field(default="roundtable", pattern="^(roundtable|relay)$")
    member_slugs: list[str] = Field(min_length=2, max_length=6)
    initial_message: str = Field(default="", max_length=4000)


class BotGroupMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class AgentMemoryReview(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")


class StrategyCreate(BaseModel):
    title: str = Field(min_length=1)
    body: str = Field(min_length=1)
    source_case_id: str | None = None
