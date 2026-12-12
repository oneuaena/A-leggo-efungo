export const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8000";

export type CaseType = "wage_arrears" | "illegal_dismissal" | "overtime_no_contract" | "general_labor";

export type CaseParty = {
  id: string | null;
  name: string;
  role_label: string;
  entity_type: string;
  contact: string;
  evidence_ids: string[];
};

export type CaseSummary = {
  last_message_at?: string | null;
  last_message?: string | null;
  id: string;
  title: string;
  case_type: CaseType | string;
  practice_area: string;
  practice_area_name: string;
  party_role: string;
  party_role_name: string;
  procedural_stage: string;
  document_kinds: string[];
  draft_sections: Record<string, string[]>;
  region_code: string;
  region_label: string;
  local_coverage_status: string;
  local_coverage_notice: string;
  region_reanalysis_required: boolean;
  status: string;
  lifecycle_stage: string;
  summary: string;
  origin: string;
  created_at: string;
  updated_at: string;
  unread_count: number;
  halted: boolean;
  deliverables_ready: boolean;
  evidence_schedule_available?: boolean;
  model_status: ModelStop[];
};

export type ModelStop = {
  agent: string;
  step: string;
  needs_model: boolean;
  stopped: boolean;
  reason: string;
};

export type AgentState = {
  id: string;
  slug: string;
  display_name: string;
  role: string;
  origin: string;
  created_by: string;
  status: string;
  runtime: string;
  last_task_status: string | null;
  last_task_kind: string | null;
  progress: number;
  disabled_by: string | null;
};

export type FactNode = {
  id: string;
  kind: string;
  content: string;
  evidence_ids: string[];
  event_time: string | null;
  created_by_agent: string;
};

export type EvidenceRole = "own_material" | "opponent_complaint" | "opponent_defense" | "counterclaim" |
  "counter_evidence" | "first_instance_judgment";

export type EvidenceReview = {
  authenticity_risk?: string;
  legality_risk?: string;
  relevance?: string;
  original_status?: string;
};

export type EvidenceItem = {
  id: string;
  filename: string;
  mime: string;
  source_kind: string;
  document_role?: EvidenceRole;
  probative_review?: EvidenceReview;
  created_at: string;
  char_count?: number;
  excerpt: string;
};

export type EvidenceDetail = {
  id: string;
  case_id: string;
  filename: string;
  mime: string;
  source_kind: string;
  document_role?: EvidenceRole;
  probative_review?: EvidenceReview;
  created_at: string;
  char_count: number;
  raw_text: string;
};

export type Citation = {
  id: string;
  statute_name: string;
  article_no: string;
  text: string;
  source: string;
  conclusion: string;
  needs_verification: boolean;
  region_code: string;
  is_current_region: boolean;
};

export type ActionItem = {
  id: string;
  title: string;
  detail: string;
  status: string;
  required_kind: string;
  action_kind: string;
  created_at: string;
};

export type CaseDetail = CaseSummary & {
  parties: CaseParty[];
  progress: Record<string, number>;
  agents: AgentState[];
  evidence: EvidenceItem[];
  facts: FactNode[];
  citations: Citation[];
  actions: ActionItem[];
};

export type DemoScenario = {
  key: string;
  case_type: CaseType | string;
  label: string;
  title: string;
  summary: string;
  description: string;
  initial_files: string[];
  supplement_files: string[];
};

export type DeliverablesResponse = {
  plan_markdown: string;
  application_markdown: string;
  evidence_schedule_markdown: string;
  disclaimer: string;
};

export type LawyerReviewOutcome = "approved" | "changes_required";
export type LawyerReviewStatus = "not_reviewed" | LawyerReviewOutcome;
export type LawyerReviewHistoryEntry = {
  id: string;
  reviewer_name: string;
  license_number: string | null;
  outcome: LawyerReviewOutcome;
  notes: string | null;
  reviewed_at: string;
  document_hash: string;
  identity_verified: false;
  is_current_document: boolean;
};
export type LawyerReviewRecord = {
  status: LawyerReviewStatus;
  reviewer_name: string | null;
  license_number: string | null;
  outcome: LawyerReviewOutcome | null;
  notes: string | null;
  reviewed_at: string | null;
  document_hash: string | null;
  identity_verified: false;
  history: LawyerReviewHistoryEntry[];
};

export type KbArticle = {
  id: string;
  statute: string;
  article: string;
  title?: string;
  topics: string[];
  text: string;
  source_url: string;
  base_source_url?: string;
  version_date: string;
  effective_date: string;
  jurisdiction: string;
  applicability: Record<string, string | null>;
  official_status: string;
  needs_verification: boolean;
  validity_note?: string;
};

export type KbSearchResponse = {
  query: string;
  total: number;
  statutes: string[];
  topics: string[];
  region_code: string;
  practice_area: string;
  region_label: string;
  local_coverage_status: string;
  local_coverage_notice: string;
  articles: KbArticle[];
};

export type CaseSearchHit = {
  type: "evidence" | "fact" | "citation" | "war_room" | "message" | string;
  id: string;
  title: string;
  snippet: string;
  score: number;
  created_at: string;
  meta: Record<string, unknown>;
};

export type CaseSearchResponse = {
  query: string;
  scope: string;
  hits: CaseSearchHit[];
};

export type CaseAnalytics = {
  case_id: string;
  analysis_inputs: Record<string, string | boolean>;
  case_type: string;
  employer: string | null;
  employee: string | null;
  venue: string | null;
  statute_of_limitations: {
    reference_date: string | null;
    deadline: string | null;
    days_remaining: number | null;
    status: "expired" | "urgent" | "safe" | "unknown";
    statute: string;
    note: string;
  };
  tenure?: {
    work_start: string | null;
    work_end: string | null;
    months_total: number | null;
    years_display: string;
    n_multiplier: number;
    monthly_wage: number | null;
    n_amount: number | null;
    n_plus_1_amount: number | null;
    two_n_amount: number | null;
    daily_wage_2175: number | null;
    hourly_wage_2175: number | null;
    is_reference_only: boolean;
    note: string;
  };
  amounts?: {
    principal: string | null;
    contractual_interest: string | null;
    contractual_penalty: string | null;
    claimed_total: string | null;
    note: string;
  };
  maximum_protection_period?: { deadline: string | null; note: string };
  criminal_milestones?: Record<string, string | null>;
  reconsideration_required?: boolean | null;
  coverage: {
    evidence_count: number;
    parsed_evidence_count: number;
    fact_counts: Record<string, number>;
    total_facts: number;
    citation_count: number;
    verified_citation_count: number;
    open_actions_count: number;
    open_challenges_count: number;
    evidence_fact_links: {
      evidence_id: string;
      filename: string;
      char_count: number;
      fact_ids: string[];
    }[];
    unlinked_evidence_ids: string[];
  };
};

export type HearingFeedbackDetail = {
  score: number;
  verdict: string;
  strengths: string[];
  risks: string[];
  improved_answer: string;
};

export type HearingDrill = {
  id: string;
  case_id: string;
  role: string;
  question: string;
  risk_point: string;
  suggested_answer: string;
  evidence_refs: string[];
  caution: string;
  user_answer: string;
  ai_feedback: string;
  ai_feedback_detail: HearingFeedbackDetail | null;
  created_at: string;
  updated_at: string;
};

export type ChatMessage = {
  id: string;
  case_id: string;
  channel: string;
  sender: string;
  sender_name: string;
  body: string;
  disagreement: boolean;
  disagreement_tag: string | null;
  proactive: boolean;
  related_action_id: string | null;
  dedupe_key: string | null;
  read_at: string | null;
  created_at: string;
};

export type BotGroup = {
  id: string;
  case_id: string;
  name: string;
  purpose: string;
  reply_mode: "roundtable" | "relay";
  member_slugs: string[];
  created_by: string;
  created_by_name: string;
  status: string;
  created_at: string;
};

export type BotGroupMessage = {
  id: string;
  case_id: string;
  channel: string;
  sender: string;
  sender_name: string;
  body: string;
  addresses_message_id: string | null;
  created_at: string;
};

export type BotGroupTask = {
  id: string;
  agent_id: string;
  status: string;
  progress: number;
  trigger_message_id: string;
  reply_message_id: string | null;
};

export type AgentMemory = {
  id: string;
  case_id: string;
  agent_slug: string;
  agent_name: string;
  content: string;
  content_hash: string;
  status: "candidate" | "approved" | "rejected" | "archived" | string;
  version: number;
  source_task_id: string | null;
  source_task_kind: string;
  created_at: string;
  reviewed_at: string | null;
  reviewed_by: string | null;
};

export type BotGroupCreateResponse = {
  group: BotGroup;
  initial_message: BotGroupMessage | null;
  tasks: BotGroupTask[];
};

export type BotGroupMessageResponse = {
  message: BotGroupMessage;
  tasks: BotGroupTask[];
};

export type AuditEntry = {
  id: string;
  actor: string;
  action: string;
  payload: Record<string, unknown>;
  created_at: string;
};

export type StrategyRule = {
  id: string;
  title: string;
  body: string;
  status: string;
  source_case_id: string | null;
  created_at: string;
  reviewed_at: string | null;
};

export type BotRow = {
  id: string;
  slug: string;
  display_name: string;
  role: string;
  status: string;
  origin: string;
  created_by: string;
  tool_allowlist: string[];
  tool_denylist: string[];
  system_prompt: string;
};

export type StreamEvent = {
  id: number | null;
  event_type: string;
  case_id: string;
  payload: Record<string, unknown>;
  created_at?: string;
};

export const STAGES = ["接受委托", "建立案卷", "研究与证据分析", "对抗审查", "方案与执行", "归档反思"];

export const STATUS_LABEL: Record<string, string> = {
  intake: "接受委托",
  analyzing: "分析中",
  adversarial_review: "对抗审查",
  failed: "处理未完成",
  waiting_user: "等待你补件",
  pending_verification: "待核验",
  approved: "AI 审查通过（待律师复核）",
  archived: "已归档",
};

export const CASE_TYPE_LABEL: Record<string, string> = {
  social_security: "社会保障",
  general_legal: "其他个人法律事务",
  administrative_reconsideration: "行政复议",
  wage_arrears: "欠薪争议",
  illegal_dismissal: "违法解除 (2N)",
  overtime_no_contract: "加班 / 未签合同",
  general_labor: "综合劳动争议",
};

export const RUNTIME_LABEL: Record<string, string> = {
  running: "进行中",
  waiting_dep: "等待前序",
  suspended: "已挂起",
  idle: "空闲",
  queued: "排队",
  failed: "失败",
  disabled: "已停用",
  done: "空闲",
};

export const FACT_LABEL: Record<string, string> = {
  confirmed_fact: "已记载",
  user_claim: "当事人主张",
  unverified_inference: "未经证实的推断",
};

export const BARS = ["事实梳理", "证据分析", "法律研究", "对抗论证", "独立审查"];

export type PracticeArea = {
  slug: string;
  display_name: string;
  summary: string;
  case_types: string[];
  default_case_type: string;
  case_type_labels: Record<string, string>;
  party_roles: Record<string, string>;
  knowledge_base: string | null;
  coverage_status: string;
  coverage_notice: string;
  has_knowledge_base: boolean;
  deliverables: string[];
  routine_kinds: string[];
  arbitration_application: boolean;
};

export type TeamPackBot = {
  name: string;
  role: string;
  mandate: string;
  tools: string[];
};

export type TeamPackGroup = {
  name: string;
  purpose: string;
  members: string[];
  reply_mode: string;
};

export type TeamPackSkill = {
  slug: string;
  title: string;
  description: string;
  prompt: string;
};

export type TeamPackRoutine = {
  kind: string;
  title: string;
  prompt: string;
  interval_minutes: number;
};

export type TeamPack = {
  slug: string;
  name: string;
  description: string;
  practice_area: string;
  practice_area_name: string;
  version: number;
  author: string;
  shared_instructions: string;
  bots: TeamPackBot[];
  groups: TeamPackGroup[];
  skills: TeamPackSkill[];
  routines: TeamPackRoutine[];
  playbook: string;
  source: string;
  warnings: string[];
  coverage_status: string;
  coverage_notice: string;
};

export type TeamPackPreview = TeamPack & {
  would_create: { bots: number; groups: number; skills: number; routines: number };
  safety: {
    carries_credentials: boolean;
    carries_conversations: boolean;
    carries_memory: boolean;
    carries_computer_access: boolean;
    routines_start_paused: boolean;
    tools_limited_to_delegable: boolean;
    requires_lawyer_review: boolean;
  };
  area_has_knowledge_base: boolean;
};

export type TeamPackApplyReport = {
  ok: boolean;
  pack: { slug: string; name: string; practice_area: string };
  bots: { name: string; ok: boolean; slug?: string; reason?: string; stripped_tools?: string[] }[];
  groups: { name: string; ok: boolean; reason?: string; member_slugs?: string[] }[];
  skills: { slug: string; ok: boolean; reason?: string }[];
  routines: { kind: string; title: string; ok: boolean; reason?: string; enabled?: boolean }[];
  warnings: string[];
  shared_instructions?: string;
};

export type NotificationProvider = "webhook" | "bark" | "ntfy" | "smtp";

export type NotificationTarget = {
  provider: NotificationProvider;
  enabled: boolean;
};

export type NotificationTargetsResponse = {
  targets: NotificationTarget[];
  max_attempts: number;
};

export type NotificationTargetWrite = {
  enabled: boolean;
  url: string;
  smtp_host: string;
  smtp_port: 465 | 587;
  sender: string;
  recipient: string;
  username: string;
  token: string;
};

export type NotificationTestResult = {
  provider: NotificationProvider;
  ok: boolean;
  error: string | null;
};

export type NotificationDelivery = {
  id: string;
  case_id: string;
  provider: string;
  status: string;
  attempts: number;
  last_error: string | null;
  deadline: boolean;
  created_at: string;
  updated_at: string;
  can_retry: boolean;
};

export type NotificationRetryResult = {
  id: string;
  status: string;
  retried: boolean;
  attempts?: number;
  reason?: string;
}
