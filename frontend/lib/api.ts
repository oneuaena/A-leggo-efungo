import {
  API_BASE,
  type CaseAnalytics,
  type CaseDetail,
  type CaseSearchResponse,
  type CaseSummary,
  type ChatMessage,
  type BotGroup,
  type BotGroupCreateResponse,
  type BotGroupMessage,
  type BotGroupMessageResponse,
  type BotGroupTask,
  type AgentMemory,
  type DeliverablesResponse,
  type DemoScenario,
  type EvidenceDetail,
  type EvidenceRole,
  type HearingDrill,
  type KbSearchResponse,
  type LawyerReviewRecord,
  type LawyerReviewOutcome,
  type StrategyRule,
  type PracticeArea,
  type TeamPack,
  type TeamPackPreview,
  type TeamPackApplyReport,
  type NotificationProvider,
  type NotificationTarget,
  type NotificationTargetsResponse,
  type NotificationTargetWrite,
  type NotificationTestResult,
  type NotificationDelivery,
  type NotificationRetryResult,
} from "./types";

async function parse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const raw = await response.text();
    let detail = raw || response.statusText;
    try {
      const body = JSON.parse(raw) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // Keep the server's plain-text response for non-JSON errors.
    }
    throw new Error(detail || `请求失败 ${response.status}`);
  }
  return (await response.json()) as T;
}

export async function getHealth(): Promise<{ status: string; llm_configured: boolean }> {
  return parse(await fetch(`${API_BASE}/health`));
}

export async function listCases(): Promise<CaseSummary[]> {
  return parse(await fetch(`${API_BASE}/api/cases`));
}

export async function createCase(
  title: string,
  caseType = "wage_arrears",
  summary = "",
  regionCode = "UNSET",
  practiceArea?: string,
  partyRole?: string,
): Promise<CaseSummary> {
  return parse(
    await fetch(`${API_BASE}/api/cases`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, case_type: caseType, summary, region_code: regionCode, practice_area: practiceArea, party_role: partyRole }),
    }),
  );
}

export async function listDemoScenarios(): Promise<DemoScenario[]> {
  const data = await parse<{ items: DemoScenario[] }>(await fetch(`${API_BASE}/api/cases/demo/scenarios`));
  return data.items;
}

export async function loadDemo(scenario = "wage_arrears"): Promise<CaseDetail> {
  return parse(
    await fetch(`${API_BASE}/api/cases/demo?scenario=${encodeURIComponent(scenario)}`, {
      method: "POST",
    }),
  );
}

export async function getCase(id: string): Promise<CaseDetail> {
  return parse(await fetch(`${API_BASE}/api/cases/${id}`));
}

export async function updateCaseRegion(id: string, regionCode: string): Promise<CaseSummary> {
  return parse(
    await fetch(`${API_BASE}/api/cases/${encodeURIComponent(id)}/region`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ region_code: regionCode }),
    }),
  );
}

export async function deleteCase(id: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${id}`, { method: "DELETE" }));
}

export async function startCaseAnalysis(id: string): Promise<CaseDetail> {
  return parse(await fetch(`${API_BASE}/api/cases/${id}/start`, { method: "POST" }));
}

export async function getMessages(id: string, channel = "user"): Promise<ChatMessage[]> {
  const data = await parse<{ messages: ChatMessage[] }>(
    await fetch(`${API_BASE}/api/cases/${id}/messages?channel=${channel}`),
  );
  return data.messages;
}

export async function getWarRoom(id: string): Promise<ChatMessage[]> {
  const data = await parse<{ messages: ChatMessage[] }>(await fetch(`${API_BASE}/api/cases/${id}/war-room`));
  return data.messages;
}

export async function listBotGroups(caseId: string): Promise<BotGroup[]> {
  const data = await parse<{ groups: BotGroup[] }>(
    await fetch(`${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-groups`),
  );
  return data.groups;
}

export async function createBotGroup(
  caseId: string,
  input: { name: string; purpose?: string; reply_mode?: "roundtable" | "relay"; member_slugs: string[]; initial_message?: string },
): Promise<BotGroupCreateResponse> {
  return parse(
    await fetch(`${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-groups`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export async function archiveBotGroup(caseId: string, groupId: string): Promise<BotGroup> {
  const data = await parse<{ group: BotGroup }>(
    await fetch(
      `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-groups/${encodeURIComponent(groupId)}/archive`,
      { method: "POST" },
    ),
  );
  return data.group;
}

export async function restoreBotGroup(caseId: string, groupId: string): Promise<BotGroup> {
  const data = await parse<{ group: BotGroup }>(
    await fetch(
      `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-groups/${encodeURIComponent(groupId)}/restore`,
      { method: "POST" },
    ),
  );
  return data.group;
}

export async function getBotGroupMessages(
  caseId: string,
  groupId: string,
): Promise<{ messages: BotGroupMessage[]; tasks: BotGroupTask[] }> {
  return parse(
    await fetch(
      `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-groups/${encodeURIComponent(groupId)}/messages`,
    ),
  );
}

export async function postBotGroupMessage(
  caseId: string,
  groupId: string,
  body: string,
): Promise<BotGroupMessageResponse> {
  return parse(
    await fetch(
      `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-groups/${encodeURIComponent(groupId)}/messages`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ body }),
      },
    ),
  );
}

export async function listAgentMemories(caseId: string): Promise<AgentMemory[]> {
  const data = await parse<{ memories: AgentMemory[] }>(
    await fetch(`${API_BASE}/api/cases/${encodeURIComponent(caseId)}/agent-memories`),
  );
  return data.memories;
}

export async function reviewAgentMemory(
  caseId: string,
  memoryId: string,
  decision: "approve" | "reject",
): Promise<AgentMemory> {
  const data = await parse<{ memory: AgentMemory }>(
    await fetch(
      `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/agent-memories/${encodeURIComponent(memoryId)}/review`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      },
    ),
  );
  return data.memory;
}

export async function archiveAgentMemory(caseId: string, memoryId: string): Promise<AgentMemory> {
  const data = await parse<{ memory: AgentMemory }>(
    await fetch(
      `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/agent-memories/${encodeURIComponent(memoryId)}/archive`,
      { method: "POST" },
    ),
  );
  return data.memory;
}

export async function postMessage(id: string, body: string, agentSlug: string): Promise<void> {
  await parse(
    await fetch(`${API_BASE}/api/cases/${id}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ body, agent_slug: agentSlug }),
    }),
  );
}

export type BotSkillOption = { slug: string; title: string; description: string; prompt: string; enabled: boolean };
export type BotTemplateOption = { slug: string; name: string; role: string; mandate: string; tool_allowlist: string[] };
export type BotRoutineKind = "legal_deadline_watch" | "limitation_watch" | "pending_actions_nudge" | "dossier_health_check";
export type BotRoutineType = BotRoutineKind | "custom";
export type BotRoutine = {
  id: string;
  case_id: string;
  kind: BotRoutineType;
  enabled: boolean;
  interval_minutes: number;
  title: string | null;
  prompt: string | null;
  next_run_at: string;
  last_run_at: string | null;
  last_status: "notified" | "clear" | "error" | "running" | null;
  last_error: string | null;
  last_output: string | null;
  running_since: string | null;
  created_at: string;
  updated_at: string;
};

export type ChatStreamHandlers = {
  onMeta?: (value: { case_id: string; user_message_id: string; agent_slug: string; agent_name: string }) => void;
  onDelta?: (text: string) => void;
  onDone?: (value: { case_id: string; assistant_message_id: string }) => void;
};

async function consumeChatStream(response: Response, handlers: ChatStreamHandlers): Promise<void> {
  if (!response.ok) {
    const raw = await response.text();
    let detail = raw || response.statusText;
    try {
      const body = JSON.parse(raw) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // Keep the server's plain-text response for non-JSON errors.
    }
    throw new Error(detail || `请求失败 ${response.status}`);
  }
  if (!response.body) throw new Error("浏览器不支持读取流式回复");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;
  const dispatch = (frame: string) => {
    let eventName = "message";
    const data: string[] = [];
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
    }
    if (!data.length) return;
    let value: Record<string, unknown>;
    try {
      value = JSON.parse(data.join("\n")) as Record<string, unknown>;
    } catch {
      throw new Error("流式回复格式无效");
    }
    if (eventName === "meta") {
      handlers.onMeta?.(value as unknown as Parameters<NonNullable<ChatStreamHandlers["onMeta"]>>[0]);
    } else if (eventName === "delta" && typeof value.text === "string") {
      handlers.onDelta?.(value.text);
    } else if (eventName === "done") {
      completed = true;
      handlers.onDone?.(value as unknown as Parameters<NonNullable<ChatStreamHandlers["onDone"]>>[0]);
    } else if (eventName === "error") {
      throw new Error(typeof value.message === "string" ? value.message : "模型调用失败，回复未保存");
    }
  };
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() || "";
      for (const frame of frames) dispatch(frame);
      if (done) break;
    }
    if (buffer.trim()) dispatch(buffer);
    if (!completed) throw new Error("回复流意外结束，未保存完整回复");
  } finally {
    if (!completed) await reader.cancel().catch(() => undefined);
  }
}

async function startChatStream(
  url: string,
  body: string,
  skillSlug: string | undefined,
  handlers: ChatStreamHandlers,
  extra: Record<string, unknown> = {},
): Promise<void> {
  await consumeChatStream(
    await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ body, skill_slug: skillSlug || null, ...extra }),
    }),
    handlers,
  );
}

export type ChatOptions = {
  mode: "model" | "guide" | "statute";
  case_type?: string;
  party_role?: string;
};

export async function streamChatMessage(
  caseId: string,
  body: string,
  skillSlug: string | undefined,
  handlers: ChatStreamHandlers,
  options?: ChatOptions,
): Promise<void> {
  return startChatStream(`${API_BASE}/api/cases/${caseId}/messages/stream`, body, skillSlug, handlers, options);
}

export async function bootstrapChat(
  body: string,
  skillSlug: string | undefined,
  handlers: ChatStreamHandlers,
  regionCode = "UNSET",
  options?: ChatOptions,
): Promise<void> {
  return startChatStream(`${API_BASE}/api/chat/bootstrap`, body, skillSlug, handlers, { region_code: regionCode, ...options });
}

export async function bootstrapChatWithFiles(
  body: string,
  skillSlug: string | undefined,
  files: File[],
  handlers: ChatStreamHandlers,
  regionCode = "UNSET",
  options?: ChatOptions,
): Promise<void> {
  const form = new FormData();
  form.append("body", body);
  form.append("skill_slug", skillSlug || "");
  form.append("region_code", regionCode);
  for (const [key, value] of Object.entries(options ?? {})) if (value) form.append(key, value);
  for (const file of files) form.append("files", file, file.name);
  const response = await fetch(`${API_BASE}/api/chat/bootstrap-with-files`, {
    method: "POST",
    headers: { Accept: "text/event-stream" },
    body: form,
  });
  return consumeChatStream(response, handlers);
}

export async function listBotSkills(includeDisabled = false): Promise<BotSkillOption[]> {
  const data = await parse<{ skills: BotSkillOption[] }>(
    await fetch(`${API_BASE}/api/bot/skills?include_disabled=${includeDisabled ? "true" : "false"}`),
  );
  return data.skills;
}

export async function createBotSkill(input: {
  slug: string;
  title: string;
  description: string;
  prompt: string;
}): Promise<BotSkillOption> {
  const data = await parse<{ skill: BotSkillOption }>(
    await fetch(`${API_BASE}/api/bot/skills`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
  return data.skill;
}

export async function updateBotSkill(
  slug: string,
  patch: Partial<Pick<BotSkillOption, "title" | "description" | "prompt" | "enabled">>,
): Promise<BotSkillOption> {
  const data = await parse<{ skill: BotSkillOption }>(
    await fetch(`${API_BASE}/api/bot/skills/${encodeURIComponent(slug)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  );
  return data.skill;
}

export async function deleteBotSkill(slug: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/bot/skills/${encodeURIComponent(slug)}`, { method: "DELETE" }));
}

export async function listBotTemplates(): Promise<BotTemplateOption[]> {
  const data = await parse<{ templates: BotTemplateOption[] }>(await fetch(`${API_BASE}/api/bot/templates`));
  return data.templates;
}

export async function createBotFromTemplate(caseId: string, slug: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${caseId}/bot-templates/${slug}`, { method: "POST" }));
}

export async function listCaseBotRoutines(caseId: string): Promise<BotRoutine[]> {
  const data = await parse<{ routines: BotRoutine[] }>(await fetch(`${API_BASE}/api/cases/${caseId}/bot-routines`));
  return data.routines;
}

export async function createCustomCaseBotRoutine(
  caseId: string,
  input: { title: string; prompt: string; interval_minutes: number },
): Promise<BotRoutine> {
  const data = await parse<{ routine: BotRoutine }>(
    await fetch(`${API_BASE}/api/cases/${caseId}/bot-routines/custom`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
  return data.routine;
}

export async function upsertCaseBotRoutine(
  caseId: string,
  kind: BotRoutineKind,
  intervalMinutes: number,
): Promise<BotRoutine> {
  const data = await parse<{ routine: BotRoutine }>(
    await fetch(`${API_BASE}/api/cases/${caseId}/bot-routines`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, interval_minutes: intervalMinutes }),
    }),
  );
  return data.routine;
}

export async function updateCaseBotRoutine(
  caseId: string,
  routineId: string,
  patch: { enabled?: boolean; interval_minutes?: number; title?: string; prompt?: string },
): Promise<BotRoutine> {
  const data = await parse<{ routine: BotRoutine }>(
    await fetch(`${API_BASE}/api/cases/${caseId}/bot-routines/${routineId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  );
  return data.routine;
}

export async function runCaseBotRoutine(
  caseId: string,
  routineId: string,
): Promise<{ routine: BotRoutine; notified: boolean; discarded?: boolean; running?: boolean }> {
  return parse<{ routine: BotRoutine; notified: boolean; discarded?: boolean; running?: boolean }>(
    await fetch(`${API_BASE}/api/cases/${caseId}/bot-routines/${routineId}/run-now`, {
      method: "POST",
    }),
  );
}

export async function deleteCaseBotRoutine(caseId: string, routineId: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${caseId}/bot-routines/${routineId}`, { method: "DELETE" }));
}

export async function markRead(id: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${id}/read`, { method: "POST" }));
}

export async function uploadEvidence(id: string, file: File, deferIntake = false): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  const query = deferIntake ? "?defer_intake=true" : "";
  await parse(await fetch(`${API_BASE}/api/cases/${id}/evidence${query}`, { method: "POST", body: form }));
}

export async function uploadEvidenceBatch(
  id: string,
  files: File[],
  deferIntake = false,
  documentRole: EvidenceRole = "own_material",
): Promise<{
  items: { id: string; filename: string; parsed: boolean; char_count: number; error: string | null }[];
  uploaded_count: number;
  parsed_count: number;
  failed_count: number;
}> {
  const form = new FormData();
  for (const file of files) {
    form.append("files", file);
  }
  const query = new URLSearchParams({ defer_intake: String(deferIntake), document_role: documentRole });
  return parse(await fetch(`${API_BASE}/api/cases/${id}/evidence/batch?${query}`, { method: "POST", body: form }));
}

export async function uploadTextEvidence(
  id: string,
  filename: string,
  text: string,
  autoStart = false,
  documentRole: EvidenceRole = "own_material",
): Promise<{ id: string; filename: string; parsed: boolean; char_count: number; started: boolean }> {
  return parse(
    await fetch(`${API_BASE}/api/cases/${id}/evidence/text`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename, text, auto_start: autoStart, document_role: documentRole }),
    }),
  );
}

export async function fetchEvidenceDetail(caseId: string, evidenceId: string): Promise<EvidenceDetail> {
  return parse(await fetch(`${API_BASE}/api/cases/${caseId}/evidence/${evidenceId}`));
}

export function evidenceOriginalUrl(caseId: string, evidenceId: string): string {
  return `${API_BASE}/api/cases/${caseId}/evidence/${evidenceId}/original`;
}

export async function deleteEvidence(caseId: string, evidenceId: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${caseId}/evidence/${evidenceId}`, { method: "DELETE" }));
}

export async function submitSupplement(id: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${id}/demo/supplement`, { method: "POST" }));
}

export async function submitAction(caseId: string, actionId: string, note: string): Promise<void> {
  await parse(
    await fetch(`${API_BASE}/api/cases/${caseId}/actions/${actionId}/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note }),
    }),
  );
}

export async function stopRun(id: string): Promise<CaseDetail> {
  return parse(await fetch(`${API_BASE}/api/cases/${id}/stop`, { method: "POST" }));
}

export async function resumeRun(id: string): Promise<CaseDetail> {
  return parse(await fetch(`${API_BASE}/api/cases/${id}/resume`, { method: "POST" }));
}

export async function archiveCase(id: string): Promise<CaseDetail> {
  return parse(await fetch(`${API_BASE}/api/cases/${id}/archive`, { method: "POST" }));
}

export async function getAudit(
  id: string,
): Promise<{ actor: string; action: string; payload: Record<string, unknown>; created_at: string; id: string }[]> {
  const data = await parse<{
    entries: { actor: string; action: string; payload: Record<string, unknown>; created_at: string; id: string }[];
  }>(await fetch(`${API_BASE}/api/cases/${id}/audit`));
  return data.entries;
}

export async function getDeliverables(id: string): Promise<DeliverablesResponse> {
  return parse(await fetch(`${API_BASE}/api/cases/${id}/deliverables`));
}

export async function getLawyerReview(caseId: string): Promise<LawyerReviewRecord> {
  return parse(await fetch(`${API_BASE}/api/cases/${caseId}/lawyer-review`));
}

export async function submitLawyerReview(
  caseId: string,
  input: {
    reviewer_name: string;
    license_number?: string;
    outcome: LawyerReviewOutcome;
    notes?: string;
  },
): Promise<LawyerReviewRecord> {
  return parse(
    await fetch(`${API_BASE}/api/cases/${caseId}/lawyer-review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export function deliverablesExportUrl(
  caseId: string,
  doc: "plan" | "application" | "evidence_schedule" | "all" = "all",
  format: "docx" | "md" = "docx",
): string {
  return `${API_BASE}/api/cases/${caseId}/deliverables/export?doc=${doc}&format=${format}`;
}

export async function searchKb(params: {
  q?: string;
  statute?: string;
  topic?: string;
  limit?: number;
  caseId?: string | null;
}): Promise<KbSearchResponse> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.statute) qs.set("statute", params.statute);
  if (params.topic) qs.set("topic", params.topic);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.caseId) qs.set("case_id", params.caseId);
  return parse(await fetch(`${API_BASE}/api/kb/search?${qs.toString()}`));
}

export async function searchCase(caseId: string, q: string, scope = "all"): Promise<CaseSearchResponse> {
  const qs = new URLSearchParams({ q, scope });
  return parse(await fetch(`${API_BASE}/api/cases/${caseId}/search?${qs.toString()}`));
}

export async function fetchCaseAnalytics(caseId: string): Promise<CaseAnalytics> {
  return parse(await fetch(`${API_BASE}/api/cases/${caseId}/analytics`));
}

export async function fetchMockHearing(caseId: string): Promise<HearingDrill[]> {
  const data = await parse<{ items: HearingDrill[] }>(await fetch(`${API_BASE}/api/cases/${caseId}/mock-hearing`));
  return data.items;
}

export async function generateMockHearing(caseId: string): Promise<HearingDrill[]> {
  const data = await parse<{ items: HearingDrill[] }>(
    await fetch(`${API_BASE}/api/cases/${caseId}/mock-hearing/generate`, { method: "POST" }),
  );
  return data.items;
}

export async function submitMockAnswer(caseId: string, drillId: string, answer: string): Promise<HearingDrill> {
  return parse(
    await fetch(`${API_BASE}/api/cases/${caseId}/mock-hearing/${drillId}/answer`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answer }),
    }),
  );
}

export async function listRules(): Promise<StrategyRule[]> {
  const data = await parse<{ rules: StrategyRule[] }>(await fetch(`${API_BASE}/api/strategy-rules`));
  return data.rules;
}

export async function createStrategyRule(
  title: string,
  body: string,
  sourceCaseId: string | null = null,
): Promise<StrategyRule> {
  return parse<StrategyRule>(
    await fetch(`${API_BASE}/api/strategy-rules`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, body, source_case_id: sourceCaseId }),
    }),
  );
}

export async function verifyRule(id: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/strategy-rules/${id}/verify`, { method: "POST" }));
}

export async function rollbackRule(id: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/strategy-rules/${id}/rollback`, { method: "POST" }));
}

export async function retireBot(caseId: string, botId: string): Promise<void> {
  await parse(await fetch(`${API_BASE}/api/cases/${caseId}/bots/${botId}/retire`, { method: "POST" }));
}

export async function listPracticeAreas(): Promise<PracticeArea[]> {
  const data = await parse<{ practice_areas: PracticeArea[] }>(
    await fetch(`${API_BASE}/api/practice-areas`),
  );
  return data.practice_areas;
}

export async function listTeamPacks(): Promise<TeamPack[]> {
  const data = await parse<{ packs: TeamPack[] }>(await fetch(`${API_BASE}/api/team-packs`));
  return data.packs;
}

export async function getTeamPack(slug: string): Promise<TeamPack> {
  const data = await parse<{ pack: TeamPack }>(await fetch(`${API_BASE}/api/team-packs/${slug}`));
  return data.pack;
}

export async function previewTeamPack(content: string): Promise<TeamPackPreview> {
  const data = await parse<{ preview: TeamPackPreview }>(
    await fetch(`${API_BASE}/api/team-packs/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    }),
  );
  return data.preview;
}

export async function applyTeamPack(caseId: string, content: string): Promise<TeamPackApplyReport> {
  return parse<TeamPackApplyReport>(
    await fetch(`${API_BASE}/api/cases/${caseId}/team-packs/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    }),
  );
}

export async function exportTeamPack(caseId: string, name: string, slug: string): Promise<string> {
  const data = await parse<{ content: string }>(
    await fetch(`${API_BASE}/api/cases/${caseId}/team-packs/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, slug }),
    }),
  );
  return data.content;
}

export async function listNotificationTargets(): Promise<NotificationTargetsResponse> {
  return parse<NotificationTargetsResponse>(await fetch(`${API_BASE}/api/notifications`));
}

export async function saveNotificationTarget(
  provider: NotificationProvider,
  body: NotificationTargetWrite,
): Promise<NotificationTarget> {
  return parse<NotificationTarget>(
    await fetch(`${API_BASE}/api/notifications/${provider}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
}

export async function deleteNotificationTarget(
  provider: NotificationProvider,
): Promise<NotificationTarget> {
  return parse<NotificationTarget>(
    await fetch(`${API_BASE}/api/notifications/${provider}`, { method: "DELETE" }),
  );
}

export async function testNotificationTarget(
  provider: NotificationProvider,
): Promise<NotificationTestResult> {
  return parse<NotificationTestResult>(
    await fetch(`${API_BASE}/api/notifications/${provider}/test`, { method: "POST" }),
  );
}

export async function listNotificationDeliveries(
  limit = 50,
): Promise<NotificationDelivery[]> {
  const data = await parse<{ deliveries: NotificationDelivery[] }>(
    await fetch(`${API_BASE}/api/notifications/deliveries?limit=${limit}`),
  );
  return data.deliveries;
}

export async function retryNotificationDelivery(
  deliveryId: string,
): Promise<NotificationRetryResult> {
  return parse<NotificationRetryResult>(
    await fetch(`${API_BASE}/api/notifications/deliveries/${deliveryId}/retry`, {
      method: "POST",
    }),
  );
}
