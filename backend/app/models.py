"""SQLModel tables. Fields required by the Round 1 plan are all present."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import Column
from sqlalchemy.types import JSON
from sqlmodel import Field, SQLModel

from app.clock import now_iso


def _json_list() -> list:
    return []


class Case(SQLModel, table=True):
    id: str = Field(primary_key=True)
    title: str
    status: str = Field(index=True)
    lifecycle_stage: str
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    summary: str = ""
    origin: str = "manual"
    case_type: str = Field(default="wage_arrears")
    practice_area: str = ""
    party_role: str = ""
    procedural_stage: str = ""
    analysis_inputs: dict = Field(default_factory=dict, sa_column=Column(JSON))
    procedure_profile: dict = Field(default_factory=dict, sa_column=Column(JSON))
    dispute_tags: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    region_code: str = Field(default="UNSET", index=True)
    region_reanalysis_required: bool = Field(default=False, index=True)
    plan_markdown: Optional[str] = None
    application_markdown: Optional[str] = None
    reminder_sent: bool = Field(default=False)
    wait_batch_id: str = Field(default="")
    halted: bool = Field(default=False)
    model_status: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    lawyer_review_status: str = Field(default="not_reviewed", index=True)
    lawyer_review_reviewer_name: Optional[str] = None
    lawyer_review_license_number: Optional[str] = None
    lawyer_review_outcome: Optional[str] = None
    lawyer_review_notes: Optional[str] = None
    lawyer_reviewed_at: Optional[str] = None
    lawyer_review_document_hash: Optional[str] = None


class LawyerReviewHistory(SQLModel, table=True):
    """Append-only declarations of human review, bound to an exact document hash."""

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    reviewer_name: str
    license_number: Optional[str] = None
    outcome: str
    notes: Optional[str] = None
    document_hash: str = Field(index=True)
    identity_verified: bool = Field(default=False)
    reviewed_at: str = Field(default_factory=now_iso, index=True)


class CaseParty(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(foreign_key="case.id", index=True)
    name: str
    role_label: str
    entity_type: str
    contact: str = ""
    evidence_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))


class Evidence(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    filename: str
    mime: str = "text/plain"
    raw_text: str = ""
    source_kind: str = "user_upload"
    storage_path: str = ""
    document_role: str = "own_material"
    probative_review: dict = Field(default_factory=dict, sa_column=Column(JSON))
    created_at: str = Field(default_factory=now_iso)


class LegalElement(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(foreign_key="case.id", index=True)
    category: str
    claim_basis: str
    element: str
    burden: str
    evidence_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    coverage: str = "unverified"
    created_at: str = Field(default_factory=now_iso)


class LegalDeadline(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(foreign_key="case.id", index=True)
    kind: str
    anchor_date: Optional[str] = None
    due_date: str
    user_entered: bool = False


class FactNode(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    kind: str
    content: str
    evidence_ids: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    event_time: Optional[str] = None
    created_by_agent: str = ""
    stable_key: str = Field(default="", index=True)
    created_at: str = Field(default_factory=now_iso)


class LegalCitation(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    region_code: str = Field(default="UNSET", index=True)
    statute_name: str
    article_no: str
    text: str
    source: str
    conclusion: str = ""
    needs_verification: bool = Field(default=False)
    created_at: str = Field(default_factory=now_iso)


class AgentTask(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    agent_id: str = Field(index=True)
    status: str = Field(default="queued", index=True)
    depends_on: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    progress: int = 0
    input_ref: str = ""
    output_ref: str = ""
    task_kind: str = ""
    expected_output: str = ""
    context_task_ids: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    attempts: int = 0
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class Message(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    channel: str = Field(index=True)
    sender: str
    body: str
    disagreement: bool = Field(default=False)
    disagreement_tag: Optional[str] = None
    addresses_message_id: Optional[str] = None
    proactive: bool = Field(default=False)
    related_action_id: Optional[str] = None
    dedupe_key: Optional[str] = Field(default=None, index=True)
    read_at: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class ActionItem(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    title: str
    detail: str = ""
    status: str = Field(default="open", index=True)
    required_kind: str = "file"
    action_kind: str = Field(default="", index=True)
    created_at: str = Field(default_factory=now_iso)
    resolved_at: Optional[str] = None


class AuditLog(SQLModel, table=True):
    id: str = Field(primary_key=True)
    case_id: Optional[str] = Field(default=None, index=True)
    actor: str
    action: str = Field(index=True)
    payload_json: str = "{}"
    created_at: str = Field(default_factory=now_iso)


class StrategyRule(SQLModel, table=True):
    id: str = Field(primary_key=True)
    title: str
    body: str
    status: str = Field(default="candidate", index=True)
    source_case_id: Optional[str] = Field(default=None, index=True)
    practice_area: str = "labor_dispute"
    region_code: str = "UNSET"
    dispute_tags: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: str = Field(default_factory=now_iso)
    reviewed_at: Optional[str] = None


class AgentDefinition(SQLModel, table=True):
    id: str = Field(primary_key=True)
    slug: str = Field(index=True)
    display_name: str
    role: str
    system_prompt: str
    tool_allowlist: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    tool_denylist: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    status: str = Field(default="active", index=True)
    origin: str = Field(index=True)
    created_by: str
    case_id: Optional[str] = Field(default=None, index=True)
    created_at: str = Field(default_factory=now_iso)
    disabled_by: Optional[str] = None


class AgentMemory(SQLModel, table=True):
    """A per-case, per-Bot memory note that requires user approval before use."""

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    agent_slug: str = Field(index=True)
    scope: str = "case"
    content: str
    content_hash: str = Field(index=True)
    status: str = Field(default="candidate", index=True)
    version: int = Field(default=1)
    source_task_id: Optional[str] = Field(default=None, index=True)
    source_task_kind: str = ""
    created_at: str = Field(default_factory=now_iso)
    reviewed_at: Optional[str] = None
    reviewed_by: Optional[str] = None


class BotGroup(SQLModel, table=True):
    """A case-scoped group chat shared by a bounded roster of bots."""

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    name: str
    purpose: str = ""
    reply_mode: str = Field(default="roundtable", index=True)
    member_slugs: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    created_by: str
    created_by_name: str = ""
    status: str = Field(default="active", index=True)
    generation: int = Field(default=0)
    created_at: str = Field(default_factory=now_iso)


class DomainEvent(SQLModel, table=True):
    """Monotonic event log. SSE replays this table on reconnect."""

    id: Optional[int] = Field(default=None, primary_key=True)
    case_id: str = Field(index=True)
    event_type: str
    payload_json: str
    created_at: str = Field(default_factory=now_iso)


class HearingDrill(SQLModel, table=True):
    """Pre-hearing mock arbitration Q&A drill items and AI feedback."""

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    role: str = "仲裁员"
    question: str
    risk_point: str = ""
    suggested_answer: str = ""
    evidence_refs: list = Field(default_factory=_json_list, sa_column=Column(JSON))
    caution: str = ""
    user_answer: str = ""
    ai_feedback: str = ""
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class BotSkill(SQLModel, table=True):
    """User-facing slash command. Its prompt is appended as untrusted user intent."""

    id: str = Field(primary_key=True)
    slug: str = Field(index=True, unique=True)
    title: str
    description: str = ""
    prompt: str
    enabled: bool = Field(default=True, index=True)
    created_at: str = Field(default_factory=now_iso)


class BotRoutine(SQLModel, table=True):
    """A case-scoped scheduled check-in, either preset or user-defined."""

    id: str = Field(primary_key=True)
    case_id: str = Field(index=True)
    kind: str = Field(index=True)
    enabled: bool = Field(default=True, index=True)
    interval_minutes: int = 1440
    next_run_at: str = Field(index=True)
    title: Optional[str] = None
    prompt: Optional[str] = None
    last_run_at: Optional[str] = None
    last_status: Optional[str] = None
    last_error: Optional[str] = None
    last_output: Optional[str] = None
    running_since: Optional[str] = None
    run_claim_token: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
