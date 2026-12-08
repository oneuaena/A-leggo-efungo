import { API_BASE } from "./types";

/**
 * Frontend contract for the computer, MCP connector, and device pairing APIs.
 * These calls deliberately use the live backend only. A missing route is surfaced
 * to the user as an error instead of being replaced by sample state.
 */

export type ComputerStatus = {
  id: string;
  case_id: string;
  bot_slug: string;
  status: "stopped" | "starting" | "running" | "paused" | "failed" | "destroyed" | string;
  driver: string;
  runtime_mode: string;
  execution_location?: "unselected" | "local_bubblewrap" | "local_rootless_docker" | "remote_rootless_docker" | string;
  persistent: boolean;
  tools_enabled?: boolean;
  workspace: { id: string; root: string };
  limits: Record<string, unknown>;
  last_error: string | null;
  created_at: string;
  updated_at: string;
};

export type ComputerFile = {
  path: string;
  name: string;
  size_bytes: number;
  is_dir: boolean;
};

export type ComputerResponse = {
  computer: ComputerStatus;
  files: ComputerFile[];
};
export type ComputerFilesResponse = { path: string; entries: ComputerFile[] };

export type SharedFolderBridge = {
  id: string;
  status: string;
  write_enabled: boolean;
};

export type SharedFolderOperation = {
  id: string;
  operation: string;
  path: string;
  content_base64?: string;
};

export type SharedFolderPollResponse = { operation: SharedFolderOperation | null };

export type CommandJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "timed_out" | string;
  command_name: string;
  stdout_offset: number;
  stderr_offset: number;
  exit_code: number | null;
  timed_out: boolean;
  quota_exceeded: boolean;
  output_truncated: boolean;
  error: string | null;
  created_at: string;
  updated_at: string;
  timeout_seconds: number;
};
export type CommandResult = { computer: ComputerStatus; job: CommandJob };
export type CommandStreamUpdate = { job: CommandJob; stdout: string; stderr: string; stdout_offset: number; stderr_offset: number };

export type McpTool = {
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
  scopes: string[];
  approved: boolean;
  permissions?: ToolPermission[];
};

export type ToolPermission = { bot_slug: string; scope: "read" | "write"; enabled: boolean };

export type Connector = {
  id: string;
  case_id: string;
  name: string;
  server_url: string;
  endpoint?: string;
  stdio_command?: string | null;
  stdio_case_view?: boolean;
  stdio_args?: string[];
  stdio_env_names?: string[];
  transport: "stdio" | "streamable_http" | "sse" | string;
  status: "registered" | "connected" | "disconnected" | "error" | string;
  scopes: string[];
  tools: McpTool[];
  oauth_status: "not_required" | "not_connected" | "connected" | "revoked" | string;
  oauth_client_id_env: string | null;
  oauth_client_secret_env: string | null;
  credentials_configured: boolean;
  last_error: string | null;
  updated_at: string | null;
  callback_url?: string | null;
  oauth?: {
    authorization_endpoint: string | null;
    token_endpoint: string | null;
    revocation_endpoint: string | null;
    client_id: string | null;
    client_id_env: string | null;
    client_secret_env: string | null;
    scopes: string[];
    client_auth_method: string;
  } | null;
};

export type ConnectorApproval = {
  id: string;
  connector_id: string;
  connector_name: string;
  tool_name: string;
  requested_scopes: string[];
  reason: string;
  status: "pending" | "approved" | "denied";
  created_at: string;
  expires_at?: string;
  bot_slug?: string;
  arguments_preview?: unknown;
  target?: { connector_id: string; connector_name: string; endpoint: string; tool_name: string };
};

export type ConnectorListResponse = {
  connectors: Connector[];
  pending_approvals: ConnectorApproval[];
};

export type PairingChallenge = {
  challenge_id: string;
  pairing_code: string;
  qr_payload: string;
  qr_data_url: string | null;
  created_at: string;
  expires_at: string;
  expires_in_seconds?: number;
  case_ids: string[];
  scopes: string[];
  status?: "pending" | "claimed" | "expired" | string;
  consumed_at?: string | null;
};
export type PairingChallengeStatus = Pick<PairingChallenge, "challenge_id" | "created_at" | "expires_at" | "case_ids" | "scopes"> & {
  status: "pending" | "claimed" | "expired" | string;
  consumed_at: string | null;
};

export type PairedDevice = {
  id: string;
  label: string;
  case_ids: string[];
  scopes: string[];
  status: string;
  online: boolean;
  last_seen_at: string | null;
  token_expires_at: string | null;
  revoked_at: string | null;
};

export type DeviceListResponse = { devices: PairedDevice[] };

export type MobilePairingSession = {
  api_base_url: string;
  device: { id: string; label: string; case_ids: string[]; scopes: string[]; created_at: string };
  access_token: string;
  refresh_token: string;
  token_type: "Bearer" | string;
  token_expires_at: string;
  access_expires_in_seconds: number;
  refresh_expires_at: string;
  refresh_expires_in_seconds: number;
};

export type MobileCaseSummary = {
  id: string;
  title: string;
  status: string;
  lifecycle_stage?: string;
  summary?: string;
  updated_at?: string;
};

export type MobileMessage = {
  id: string;
  sender: string;
  sender_name: string;
  body: string;
  created_at: string;
  channel: string;
};

export type MobileAction = {
  id: string;
  title: string;
  detail: string;
  status: string;
  required_kind: string;
  action_kind: string;
  created_at: string;
};

async function parse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const raw = await response.text();
    let message = raw || response.statusText;
    try {
      const body = JSON.parse(raw) as { detail?: unknown; message?: unknown };
      if (typeof body.detail === "string") message = body.detail;
      else if (body.detail && typeof body.detail === "object") {
        const detail = body.detail as { message?: unknown; code?: unknown };
        if (typeof detail.message === "string") {
          message = typeof detail.code === "string" ? `${detail.message} (${detail.code})` : detail.message;
        }
      }
      if (message === raw && typeof body.message === "string") message = body.message;
    } catch {
      // Keep plain-text server errors visible.
    }
    throw new Error(message || `Request failed (${response.status})`);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function casePath(caseId: string): string {
  return `/api/cases/${encodeURIComponent(caseId)}`;
}

function botComputerPath(caseId: string, botSlug: string): string {
  return `${casePath(caseId)}/bots/${encodeURIComponent(botSlug)}/computer`;
}

function botDesktopPath(caseId: string, botSlug: string): string {
  return `${botComputerPath(caseId, botSlug)}/desktop`;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  return parse(await fetch(`${API_BASE}${path}`, init));
}

export async function getBotComputer(caseId: string, botSlug: string): Promise<ComputerResponse> {
  return json(botComputerPath(caseId, botSlug));
}

export async function getBotDesktopScreenshot(caseId: string, botSlug: string, signal?: AbortSignal): Promise<Blob> {
  const response = await fetch(`${API_BASE}${botDesktopPath(caseId, botSlug)}/screenshot`, {
    headers: { Accept: "image/png" },
    signal,
  });
  if (!response.ok) return parse(response);
  const contentType = response.headers.get("content-type")?.split(";")[0]?.trim().toLowerCase();
  if (contentType !== "image/png") {
    const body = await response.text().catch(() => "");
    throw new Error(body || `Bot 桌面截图接口返回了 ${contentType || "未知类型"}，预期 image/png。`);
  }
  return response.blob();
}

export async function callBotDesktopTool(
  caseId: string,
  botSlug: string,
  input: { tool_name: "click" | "type_text" | "press_key" | "hotkey" | "scroll"; arguments: Record<string, unknown>; require_human?: boolean },
): Promise<unknown> {
  return json(`${botDesktopPath(caseId, botSlug)}/call`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export type DesktopControl = "human" | "bot";

export async function desktopControl(caseId: string, botSlug: string, control?: DesktopControl): Promise<{ control: DesktopControl }> {
  return json(`${botDesktopPath(caseId, botSlug)}/control`, control ? {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ control }),
  } : undefined);
}

function botSharedFolderPath(caseId: string, botSlug: string): string {
  return `${botComputerPath(caseId, botSlug)}/shared`;
}

async function sharedFolderRequest<T>(
  caseId: string,
  botSlug: string,
  accessToken: string,
  suffix: string,
  init?: RequestInit,
): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Authorization", `Bearer ${accessToken}`);
  return parse(await fetch(`${API_BASE}${botSharedFolderPath(caseId, botSlug)}${suffix}`, { ...init, headers }));
}

export async function connectBotSharedFolder(
  caseId: string,
  botSlug: string,
  input: { write_enabled: boolean },
): Promise<{ bridge: SharedFolderBridge; access_token: string }> {
  const result = await json<{
    session_id: string;
    token: string;
    write_enabled: boolean;
  }>(`${botSharedFolderPath(caseId, botSlug)}/connect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
  return {
    bridge: { id: result.session_id, status: "connected", write_enabled: result.write_enabled },
    access_token: result.token,
  };
}

export async function pollBotSharedFolder(caseId: string, botSlug: string, accessToken: string): Promise<SharedFolderPollResponse> {
  return sharedFolderRequest(caseId, botSlug, accessToken, "/operations/next", { method: "GET" });
}

export async function heartbeatBotSharedFolder(caseId: string, botSlug: string, accessToken: string): Promise<unknown> {
  return sharedFolderRequest(caseId, botSlug, accessToken, "/heartbeat", { method: "POST" });
}

export async function completeBotSharedFolderOperation(
  caseId: string,
  botSlug: string,
  accessToken: string,
  operationId: string,
  input: { ok: boolean; result?: unknown; error?: string },
): Promise<unknown> {
  return sharedFolderRequest(
    caseId,
    botSlug,
    accessToken,
    `/operations/${encodeURIComponent(operationId)}/complete`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input) },
  );
}

export async function disconnectBotSharedFolder(caseId: string, botSlug: string, accessToken: string): Promise<unknown> {
  return sharedFolderRequest(caseId, botSlug, accessToken, "/disconnect", { method: "POST" });
}

export async function listBotFiles(caseId: string, botSlug: string, relativePath = "."): Promise<ComputerFilesResponse> {
  const query = new URLSearchParams({ path: relativePath });
  return json(`${botComputerPath(caseId, botSlug)}/files?${query.toString()}`);
}

export async function controlBotComputer(
  caseId: string,
  botSlug: string,
  action: "start" | "pause" | "resume" | "destroy",
): Promise<{ computer: ComputerStatus }> {
  return json(`${botComputerPath(caseId, botSlug)}/${action}`, { method: "POST" });
}

export async function executeBotCommand(
  caseId: string,
  botSlug: string,
  argv: string[],
  timeoutSeconds: number,
): Promise<CommandResult> {
  return json(`${botComputerPath(caseId, botSlug)}/exec`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ argv, timeout_seconds: timeoutSeconds }),
  });
}

export async function setBotComputerTools(caseId: string, botSlug: string, enabled: boolean): Promise<{ computer: ComputerStatus }> {
  return json(`${botComputerPath(caseId, botSlug)}/tools`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
}

export async function getBotCommandJob(caseId: string, botSlug: string, jobId: string): Promise<CommandJob> {
  return json(`${botComputerPath(caseId, botSlug)}/exec/${encodeURIComponent(jobId)}`);
}

export async function streamBotCommand(
  caseId: string,
  botSlug: string,
  jobId: string,
  onUpdate: (update: CommandStreamUpdate) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(`${API_BASE}${botComputerPath(caseId, botSlug)}/exec/${encodeURIComponent(jobId)}/stream`, {
    headers: { Accept: "text/event-stream" },
    signal,
  });
  if (!response.ok) throw new Error(`命令输出流连接失败 (${response.status})`);
  if (!response.body) throw new Error("浏览器不支持读取命令输出流。");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let data: string[] = [];
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() || "";
      for (const line of lines) {
        if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
        else if (line === "") {
          if (data.length) onUpdate(JSON.parse(data.join("\n")) as CommandStreamUpdate);
          data = [];
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

export async function uploadBotFile(caseId: string, botSlug: string, file: File, relativePath: string): Promise<void> {
  if (file.size > 1024 * 1024) throw new Error("单个 Bot 工作区文本文件不能超过 1 MiB。");
  const textMime = file.type.startsWith("text/") || ["application/json", "application/xml", "application/yaml"].includes(file.type);
  const textExtension = /\.(txt|md|csv|json|xml|html|css|js|ts|py|sh|yaml|yml|toml|log)$/i.test(file.name);
  if (!textMime && !textExtension) throw new Error("Bot 工作区只接收 UTF-8 文本文件。");
  const bytes = new Uint8Array(await file.arrayBuffer());
  if (bytes.includes(0)) throw new Error("Bot 工作区文件包含二进制数据，只接收 UTF-8 文本。");
  let content: string;
  try {
    content = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw new Error("文件不是有效的 UTF-8 文本，未导入到 Bot 工作区。");
  }
  await parse(await fetch(`${API_BASE}${botComputerPath(caseId, botSlug)}/files`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: relativePath, content }),
  }));
}

export async function downloadBotFile(caseId: string, botSlug: string, relativePath: string): Promise<{ path: string; content: string; size_bytes: number; sha256: string }> {
  const encodedPath = relativePath.split("/").map(encodeURIComponent).join("/");
  const response = await fetch(
    `${API_BASE}${botComputerPath(caseId, botSlug)}/files/${encodedPath}`,
  );
  return parse<{ file: { path: string; content: string; size_bytes: number; sha256: string } }>(response).then((result) => result.file);
}

export async function deleteBotFile(caseId: string, botSlug: string, relativePath: string): Promise<void> {
  const encodedPath = relativePath.split("/").map(encodeURIComponent).join("/");
  await parse(
    await fetch(`${API_BASE}${botComputerPath(caseId, botSlug)}/files/${encodedPath}`, {
      method: "DELETE",
    }),
  );
}

function connectorsPath(caseId: string): string {
  return `${casePath(caseId)}/connectors`;
}

export async function listConnectors(caseId: string): Promise<ConnectorListResponse> {
  return json(connectorsPath(caseId));
}

export async function registerConnector(
  caseId: string,
  input: {
    name: string;
    endpoint?: string;
    transport: "streamable_http" | "stdio";
    stdio_command?: string;
    stdio_case_view?: boolean;
    stdio_args?: string[];
    stdio_env_names?: string[];
    request_timeout_seconds?: number;
    oauth?: {
      authorization_endpoint: string;
      token_endpoint: string;
      revocation_endpoint?: string;
      client_id?: string;
      client_id_env?: string;
      client_secret_env?: string;
      scopes: string[];
      client_auth_method: string;
    };
  },
): Promise<Connector> {
  return json(connectorsPath(caseId), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function setConnectorToolPermission(
  caseId: string,
  connectorId: string,
  toolName: string,
  input: { bot_slug: string; scope: "read" | "write"; enabled: boolean },
): Promise<unknown> {
  return json(`${connectorsPath(caseId)}/${encodeURIComponent(connectorId)}/tools/${encodeURIComponent(toolName)}/permissions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function callConnectorTool(
  caseId: string,
  connectorId: string,
  toolName: string,
  input: { bot_slug: string; arguments: Record<string, unknown> },
): Promise<{ result?: unknown; approval?: ConnectorApproval; pending_approval?: ConnectorApproval; [key: string]: unknown }> {
  return json(`${connectorsPath(caseId)}/${encodeURIComponent(connectorId)}/tools/${encodeURIComponent(toolName)}/call`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function discoverConnector(caseId: string, connectorId: string): Promise<Connector> {
  return json(`${connectorsPath(caseId)}/${encodeURIComponent(connectorId)}/discover`, { method: "POST" });
}

export async function beginConnectorOAuth(caseId: string, connectorId: string): Promise<{ authorization_url: string; redirect_uri: string; expires_at: string }> {
  return json(`${connectorsPath(caseId)}/${encodeURIComponent(connectorId)}/oauth/start`, { method: "POST" });
}

export async function decideConnectorApproval(
  caseId: string,
  approvalId: string,
  decision: "approve" | "deny",
): Promise<ConnectorApproval> {
  return json(`${connectorsPath(caseId)}/approvals/${encodeURIComponent(approvalId)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision }),
  });
}

export async function revokeConnector(caseId: string, connectorId: string): Promise<Connector> {
  const result = await json<{ connector: Connector }>(`${connectorsPath(caseId)}/${encodeURIComponent(connectorId)}/revoke`, { method: "POST" });
  return result.connector;
}

export async function deleteConnector(caseId: string, connectorId: string): Promise<void> {
  await json(`${connectorsPath(caseId)}/${encodeURIComponent(connectorId)}`, { method: "DELETE" });
}

export async function createPairingChallenge(caseId: string, scopes: string[]): Promise<PairingChallenge> {
  return json("/api/pairing/challenges", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ case_ids: [caseId], scopes }),
  });
}

export async function getPairingChallenge(challengeId: string): Promise<PairingChallengeStatus> {
  return json(`/api/pairing/challenges/${encodeURIComponent(challengeId)}`);
}

export async function listPairedDevices(caseId: string): Promise<PairedDevice[]> {
  const result = await json<DeviceListResponse>("/api/pairing/devices");
  return result.devices.filter((device) => device.case_ids.includes(caseId));
}

export async function revokePairedDevice(deviceId: string): Promise<void> {
  await json(`/api/pairing/devices/${encodeURIComponent(deviceId)}/revoke`, { method: "POST" });
}

export async function exchangePairingCode(
  apiBaseUrl: string,
  input: { challenge_id: string; pairing_code: string; label: string },
): Promise<MobilePairingSession> {
  assertSecureRemoteBase(apiBaseUrl);
  return parse(await fetch(`${apiBaseUrl.replace(/\/$/, "")}/api/pairing/exchange`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  }));
}

export async function refreshMobileSession(session: MobilePairingSession): Promise<MobilePairingSession> {
  assertSecureRemoteBase(session.api_base_url);
  const rotated = await parse<Omit<MobilePairingSession, "api_base_url">>(await fetch(`${session.api_base_url.replace(/\/$/, "")}/api/pairing/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: session.refresh_token }),
  }));
  return { ...rotated, api_base_url: session.api_base_url };
}

export async function sendDeviceHeartbeat(session: MobilePairingSession): Promise<{ device_id: string; last_seen_at: string; online: boolean }> {
  return mobileJson(session, "/api/pairing/heartbeat", { method: "POST" });
}

export async function mobileJson<T>(session: MobilePairingSession, path: string, init?: RequestInit): Promise<T> {
  assertSecureRemoteBase(session.api_base_url);
  const headers = new Headers(init?.headers);
  headers.set("Authorization", `Bearer ${session.access_token}`);
  return parse(await fetch(`${session.api_base_url.replace(/\/$/, "")}${path}`, { ...init, headers }));
}

export async function loadMobileCase(caseId: string, session: MobilePairingSession): Promise<MobileCaseSummary> {
  return mobileJson(session, `/api/cases/${encodeURIComponent(caseId)}`);
}

export async function loadMobileMessages(caseId: string, session: MobilePairingSession): Promise<MobileMessage[]> {
  const result = await mobileJson<{ messages: MobileMessage[] }>(session, `/api/cases/${encodeURIComponent(caseId)}/messages?channel=user`);
  return result.messages;
}

export async function sendMobileMessage(caseId: string, body: string, session: MobilePairingSession): Promise<unknown> {
  return mobileJson(session, `/api/cases/${encodeURIComponent(caseId)}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ body, agent_slug: "efango" }),
  });
}

export async function loadMobileActions(caseId: string, session: MobilePairingSession): Promise<MobileAction[]> {
  const result = await mobileJson<{ actions: MobileAction[] }>(session, `/api/cases/${encodeURIComponent(caseId)}/actions`);
  return result.actions;
}

export async function submitMobileAction(caseId: string, actionId: string, note: string, session: MobilePairingSession): Promise<unknown> {
  return mobileJson(session, `/api/cases/${encodeURIComponent(caseId)}/actions/${encodeURIComponent(actionId)}/submit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note }),
  });
}

export async function loadMobileConnectorApprovals(caseId: string, session: MobilePairingSession): Promise<ConnectorApproval[]> {
  const result = await mobileJson<ConnectorListResponse>(session, `/api/cases/${encodeURIComponent(caseId)}/connectors`);
  return result.pending_approvals.filter((approval) => approval.status === "pending");
}

export async function decideMobileConnectorApproval(
  caseId: string,
  approvalId: string,
  decision: "approve" | "deny",
  session: MobilePairingSession,
): Promise<unknown> {
  return mobileJson(session, `/api/cases/${encodeURIComponent(caseId)}/connectors/approvals/${encodeURIComponent(approvalId)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision }),
  });
}

export function assertSecureRemoteBase(base: string): void {
  const url = new URL(base);
  const local = url.hostname === "localhost" || url.hostname === "127.0.0.1" || url.hostname === "[::1]";
  if (url.protocol !== "https:" && !local) throw new Error("远程手机配对只允许 HTTPS；本地开发可使用 localhost。");
}

export type PairingDiagnostics = {
  configuration_ready: boolean;
  checks: { key: string; ok: boolean; detail: string }[];
  public_proxy_live_check: string;
  templates: Record<string, string>;
};

export async function getPairingDiagnostics(): Promise<PairingDiagnostics> {
  return json("/api/pairing/diagnostics");
}
