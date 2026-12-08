"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  beginConnectorOAuth,
  callConnectorTool,
  deleteConnector,
  decideConnectorApproval,
  discoverConnector,
  listConnectors,
  registerConnector,
  revokeConnector,
  setConnectorToolPermission,
  type Connector,
  type ConnectorApproval,
} from "@/lib/workstation-api";

type Props = { caseId: string; agents?: Array<{ slug: string; display_name: string; status?: string }> };
type Draft = {
  name: string;
  transport: "streamable_http" | "stdio";
  endpoint: string;
  stdio_command: string;
  stdio_case_view: boolean;
  stdio_args_json: string;
  stdio_env_names: string;
  oauthEnabled: boolean;
  authorization_endpoint: string;
  token_endpoint: string;
  revocation_endpoint: string;
  client_id: string;
  client_id_env: string;
  client_secret_env: string;
  oauth_scopes: string;
  client_auth_method: string;
};
const EMPTY_DRAFT: Draft = {
  name: "", transport: "streamable_http", endpoint: "", stdio_command: "", stdio_case_view: false, stdio_args_json: "[]", stdio_env_names: "",
  oauthEnabled: false, authorization_endpoint: "", token_endpoint: "",
  revocation_endpoint: "", client_id: "", client_id_env: "", client_secret_env: "",
  oauth_scopes: "", client_auth_method: "client_secret_post",
};

function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function connectorTone(status: string): string {
  if (status === "connected") return "bg-emerald-100 text-emerald-800";
  if (status === "error") return "bg-rose-100 text-rose-800";
  return "bg-slate-100 text-slate-700";
}

function redactSensitive(value: unknown, depth = 0): unknown {
  if (depth > 8) return "[nested value omitted]";
  if (Array.isArray(value)) return value.map((item) => redactSensitive(item, depth + 1));
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [
      key,
      /token|secret|password|authorization|api[_-]?key|credential/i.test(key)
        ? "[redacted]"
        : redactSensitive(item, depth + 1),
    ]));
  }
  return value;
}

/** MCP server registration, tool discovery, OAuth handoff, and human approval gate. */
export function ConnectorManager({ caseId, agents = [] }: Props) {
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [approvals, setApprovals] = useState<ConnectorApproval[]>([]);
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [formOpen, setFormOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [authorizationUrl, setAuthorizationUrl] = useState("");
  const [selectedBots, setSelectedBots] = useState<Record<string, string>>({});
  const [toolArguments, setToolArguments] = useState<Record<string, string>>({});
  const [toolResults, setToolResults] = useState<Record<string, string>>({});
  const [redirectInfo, setRedirectInfo] = useState<{ uri: string; expires_at: string } | null>(null);

  const refresh = useCallback(async (initial = false) => {
    if (initial) setLoading(true);
    try {
      const result = await listConnectors(caseId);
      setConnectors(result.connectors);
      setApprovals(result.pending_approvals);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "连接器列表加载失败");
    } finally {
      if (initial) setLoading(false);
    }
  }, [caseId]);

  useEffect(() => {
    setConnectors([]);
    setApprovals([]);
    void refresh(true);
  }, [refresh]);

  useEffect(() => {
    const timer = window.setInterval(() => void refresh(), 8000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function submitRegistration(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const oauthScopes = [...new Set(draft.oauth_scopes.split(/[\s,]+/).map((scope) => scope.trim()).filter(Boolean))];
    let stdioArgs: string[] = [];
    if (draft.transport === "stdio") {
      try {
        const parsed: unknown = JSON.parse(draft.stdio_args_json || "[]");
        if (!Array.isArray(parsed) || parsed.some((item) => typeof item !== "string")) throw new Error("stdio 参数必须是字符串数组 JSON。");
        stdioArgs = parsed as string[];
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : "stdio 参数 JSON 无效");
        return;
      }
    }
    setBusyId("register");
    setError("");
    setNotice("");
    try {
      await registerConnector(caseId, {
        name: draft.name.trim(),
        transport: draft.transport,
        ...(draft.transport === "streamable_http" ? { endpoint: draft.endpoint.trim() } : {
          stdio_command: draft.stdio_command.trim(),
          stdio_case_view: draft.stdio_case_view,
          stdio_args: stdioArgs,
          stdio_env_names: [...new Set(draft.stdio_env_names.split(/[\s,]+/).map((item) => item.trim()).filter(Boolean))],
        }),
        oauth: draft.transport === "streamable_http" && draft.oauthEnabled ? {
          authorization_endpoint: draft.authorization_endpoint.trim(),
          token_endpoint: draft.token_endpoint.trim(),
          revocation_endpoint: draft.revocation_endpoint.trim() || undefined,
          client_id: draft.client_id.trim() || undefined,
          client_id_env: draft.client_id_env.trim() || undefined,
          client_secret_env: draft.client_secret_env.trim() || undefined,
          scopes: oauthScopes,
          client_auth_method: draft.client_auth_method,
        } : undefined,
      });
      setDraft(EMPTY_DRAFT);
      setFormOpen(false);
      setNotice("MCP 服务器已登记。下一步请发现工具并核对权限范围。");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "连接器登记失败");
    } finally {
      setBusyId("");
    }
  }

  async function discover(connector: Connector) {
    setBusyId(connector.id);
    setError("");
    setNotice("");
    try {
      const updated = await discoverConnector(caseId, connector.id);
      setConnectors((current) => current.map((row) => row.id === updated.id ? updated : row));
      setNotice(`已从 ${connector.name} 刷新工具目录。请检查每项工具的权限和人工审批状态。`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : `${connector.name} 工具发现失败`);
    } finally {
      setBusyId("");
    }
  }

  async function authorize(connector: Connector) {
    setBusyId(connector.id);
    setError("");
    setAuthorizationUrl("");
    try {
      const result = await beginConnectorOAuth(caseId, connector.id);
      const url = new URL(result.authorization_url, window.location.origin);
      if (url.protocol !== "https:" && url.hostname !== "localhost" && url.hostname !== "127.0.0.1") {
        throw new Error("服务器返回了非安全的 OAuth 授权地址，已阻止打开。");
      }
      setAuthorizationUrl(url.toString());
      setRedirectInfo({ uri: result.redirect_uri, expires_at: result.expires_at });
      setNotice("授权地址已由服务器生成。打开后完成第三方授权，再回到此页刷新连接器状态。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "无法开始 OAuth 授权");
    } finally {
      setBusyId("");
    }
  }

  async function decide(approval: ConnectorApproval, decision: "approve" | "deny") {
    setBusyId(approval.id);
    setError("");
    try {
      await decideConnectorApproval(caseId, approval.id, decision);
      setNotice(decision === "approve" ? "已批准这次工具调用。" : "已拒绝这次工具调用。");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "审批状态更新失败");
    } finally {
      setBusyId("");
    }
  }

  async function revokeOAuthToken(connector: Connector) {
    if (!window.confirm(`撤销 ${connector.name} 的 OAuth access / refresh token？连接器登记和工具配置会保留。`)) return;
    setBusyId(connector.id);
    setError("");
    try {
      await revokeConnector(caseId, connector.id);
      setNotice(`${connector.name} 的 OAuth 凭据已撤销，连接器仍保留。`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "OAuth 凭据撤销失败");
    } finally {
      setBusyId("");
    }
  }

  async function remove(connector: Connector) {
    if (!window.confirm(`永久删除连接器 ${connector.name}？服务器会先尝试向 OAuth 提供方撤销凭据；若上游撤销失败，连接器和加密凭据会保留以便重试。`)) return;
    setBusyId(`delete:${connector.id}`);
    setError("");
    setNotice("");
    try {
      await deleteConnector(caseId, connector.id);
      setNotice(`${connector.name} 已删除。`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "连接器删除失败；如果 OAuth 上游拒绝撤销，连接器仍会保留。 ");
    } finally {
      setBusyId("");
    }
  }

  function selectedBot(connectorId: string, toolName: string): string {
    const key = `${connectorId}:${toolName}`;
    return selectedBots[key] || agents[0]?.slug || "";
  }

  async function changePermission(connector: Connector, toolName: string, botSlug: string, scope: "read" | "write", enabled: boolean) {
    if (!botSlug) return;
    const key = `${connector.id}:${toolName}:${botSlug}:${scope}`;
    setBusyId(key);
    setError("");
    try {
      await setConnectorToolPermission(caseId, connector.id, toolName, { bot_slug: botSlug, scope, enabled });
      setNotice(`${botSlug} 的 ${toolName} ${scope} 权限已${enabled ? "启用" : "关闭"}。write 权限仍会逐次等待人工审批。`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Bot 工具权限更新失败");
    } finally {
      setBusyId("");
    }
  }

  async function invokeTool(connector: Connector, toolName: string, botSlug: string) {
    const key = `${connector.id}:${toolName}`;
    let args: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(toolArguments[key] || "{}");
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("工具参数必须是 JSON 对象。");
      args = parsed as Record<string, unknown>;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "工具参数 JSON 无效");
      return;
    }
    setBusyId(`call:${key}`);
    setError("");
    try {
      const result = await callConnectorTool(caseId, connector.id, toolName, { bot_slug: botSlug, arguments: args });
      setToolResults((current) => ({ ...current, [key]: JSON.stringify(redactSensitive(result), null, 2) }));
      if (result.pending_approval || result.approval) setNotice("写入调用已进入人工审批队列，批准前不会执行。");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "MCP 工具调用失败");
    } finally {
      setBusyId("");
    }
  }

  return (
    <section className="space-y-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" aria-label="MCP 连接器管理">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div><p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">外部工具</p><h2 className="mt-1 text-xl font-semibold text-slate-900">MCP / OAuth 连接器</h2><p className="mt-1 text-sm text-slate-600">连接器会收到提交给它的案卷数据和工具参数。登记前请核对服务器来源与每个 Bot/工具的授权；write 调用逐项人工批准后才会执行。</p></div>
        <button onClick={() => setFormOpen((open) => !open)} className="w-fit rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white">{formOpen ? "收起登记表" : "登记 MCP 服务器"}</button>
      </header>

      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}<button onClick={() => void refresh(true)} className="ml-2 font-semibold underline">重试</button></div>}
      {notice && <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{notice}</div>}
      {authorizationUrl && <div className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-3 text-sm text-blue-900"><a href={authorizationUrl} target="_blank" rel="noreferrer" className="font-semibold underline">继续 OAuth 授权</a>{redirectInfo && <p className="mt-2 break-all text-xs">回调地址：<code>{redirectInfo.uri}</code> · 授权请求有效至 {formatTime(redirectInfo.expires_at)}</p>}</div>}

      {formOpen && <form onSubmit={submitRegistration} className="grid grid-cols-1 gap-3 rounded-xl border border-slate-200 bg-slate-50 p-4 sm:grid-cols-2">
        <label className="text-sm font-medium">连接器名称<input required maxLength={100} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
        <label className="text-sm font-medium">传输协议<select value={draft.transport} onChange={(event) => setDraft({ ...draft, transport: event.target.value as Draft["transport"], oauthEnabled: false })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"><option value="streamable_http">MCP Streamable HTTP</option><option value="stdio">MCP stdio（本机 bwrap 隔离）</option></select></label>
        {draft.transport === "streamable_http" ? <>
          <label className="text-sm font-medium sm:col-span-2">MCP 服务 Endpoint<input required type="url" value={draft.endpoint} onChange={(event) => setDraft({ ...draft, endpoint: event.target.value })} placeholder="https://mcp.example.com/mcp" className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
          <label className="flex items-center gap-2 text-sm font-medium sm:col-span-2"><input type="checkbox" checked={draft.oauthEnabled} onChange={(event) => setDraft({ ...draft, oauthEnabled: event.target.checked })} />此 MCP 服务需要 OAuth 2.0</label>
        </> : <>
          <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-relaxed text-amber-900 sm:col-span-2">stdio 仅在本机 Bubblewrap 沙盒中运行。服务端必须设置 <code>MCP_STDIO_ALLOWED_COMMANDS</code> 精确可执行文件路径 JSON 数组；关闭网络，只开放运行时、此 Bot 工作区和单个临时配置文件。参数加密保存，但会传给子进程；不要将密钥放进参数，请使用服务端允许的环境变量。stdio 不支持 OAuth。</div>
          <label className="text-sm sm:col-span-2">
            <input type="checkbox" checked={draft.stdio_case_view} onChange={(event) => setDraft({ ...draft, stdio_case_view: event.target.checked })} />
            {" "}信任此连接器读取本案只读导出视图（程序阶段和登记期间）
          </label>
          <label className="text-sm font-medium sm:col-span-2">可执行文件绝对路径<input required value={draft.stdio_command} onChange={(event) => setDraft({ ...draft, stdio_command: event.target.value })} placeholder="/usr/bin/python3.12" className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-xs" /></label>
          <label className="text-sm font-medium sm:col-span-2">进程参数 JSON 数组<textarea value={draft.stdio_args_json} onChange={(event) => setDraft({ ...draft, stdio_args_json: event.target.value })} rows={3} spellCheck={false} placeholder='["-u", "server.py"]' className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-xs" /></label>
          <label className="text-sm font-medium sm:col-span-2">允许读取的环境变量名<input value={draft.stdio_env_names} onChange={(event) => setDraft({ ...draft, stdio_env_names: event.target.value })} placeholder="MCP_SERVER_TOKEN" className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-xs" /><span className="mt-1 block text-xs text-slate-500">每个名称还必须由服务端 <code>MCP_STDIO_ENV_ALLOWLIST</code> JSON 数组显式允许；仅保存名称，值由服务端临时只读配置文件传入。</span></label>
          <p className="text-xs text-slate-600 sm:col-span-2">每次发现/调用都会新建并清理独立工作区；stdio 进程不会跨请求保留状态。远程配对设备不能登记或修改本机命令。</p>
        </>}
        {draft.transport === "streamable_http" && draft.oauthEnabled && <>
          <label className="text-sm font-medium">Authorization endpoint<input required type="url" value={draft.authorization_endpoint} onChange={(event) => setDraft({ ...draft, authorization_endpoint: event.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
          <label className="text-sm font-medium">Token endpoint<input required type="url" value={draft.token_endpoint} onChange={(event) => setDraft({ ...draft, token_endpoint: event.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
          <label className="text-sm font-medium">Revocation endpoint<input type="url" value={draft.revocation_endpoint} onChange={(event) => setDraft({ ...draft, revocation_endpoint: event.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
          <label className="text-sm font-medium">Client ID<input required={!draft.client_id_env} value={draft.client_id} onChange={(event) => setDraft({ ...draft, client_id: event.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
          <label className="text-sm font-medium">Client ID 环境变量名<input required={!draft.client_id} value={draft.client_id_env} onChange={(event) => setDraft({ ...draft, client_id_env: event.target.value })} placeholder="MCP_EXAMPLE_CLIENT_ID" className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-xs" /></label>
          <label className="text-sm font-medium">Client Secret 环境变量名<input required={draft.client_auth_method !== "none"} value={draft.client_secret_env} onChange={(event) => setDraft({ ...draft, client_secret_env: event.target.value })} placeholder="MCP_EXAMPLE_CLIENT_SECRET" className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-xs" /></label>
          <label className="text-sm font-medium">OAuth scopes<input value={draft.oauth_scopes} onChange={(event) => setDraft({ ...draft, oauth_scopes: event.target.value })} placeholder="read:files write:files" className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2" /></label>
          <label className="text-sm font-medium">Client authentication<select value={draft.client_auth_method} onChange={(event) => setDraft({ ...draft, client_auth_method: event.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"><option value="client_secret_post">client_secret_post</option><option value="client_secret_basic">client_secret_basic</option><option value="none">none (public client)</option></select></label>
        </>}
        {draft.transport === "streamable_http" && <div className="text-xs leading-relaxed text-slate-600 sm:col-span-2">Client Secret 的值只由后端读取环境变量；此表只保存标准变量名，不会把密钥发给浏览器。回调地址使用后端 `MCP_OAUTH_REDIRECT_URI`，未配置时由 API 请求地址推导；回调路径为 `/api/connectors/oauth/callback`。</div>}
        <div className="flex flex-wrap gap-2 sm:col-span-2"><button disabled={busyId === "register"} className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{busyId === "register" ? "登记中…" : "登记服务"}</button><button type="button" onClick={() => setFormOpen(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm">取消</button></div>
      </form>}

      <section className="space-y-3" aria-labelledby="connector-approvals-heading">
        <div className="flex items-center justify-between"><h3 id="connector-approvals-heading" className="font-semibold">待人工审批的工具调用</h3><span className="rounded-full bg-amber-100 px-2 py-1 text-xs font-semibold text-amber-800">{approvals.length}</span></div>
        {approvals.length === 0 ? <p className="rounded-lg bg-slate-50 px-3 py-3 text-sm text-slate-600">当前没有待审批调用。</p> : <ul className="space-y-2">{approvals.map((approval) => <li key={approval.id} className="rounded-xl border border-amber-200 bg-amber-50/60 p-3">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between"><div className="min-w-0"><div className="font-semibold text-slate-900">{approval.target?.connector_name || approval.connector_name} · {approval.target?.tool_name || approval.tool_name}</div><p className="mt-1 break-all text-xs text-slate-500">目标：{approval.target?.endpoint || "服务器未返回 endpoint"}{approval.bot_slug ? ` · Bot ${approval.bot_slug}` : ""}</p><p className="mt-1 text-sm text-slate-700">{approval.reason || "服务端未提供调用说明。"}</p><div className="mt-2 flex flex-wrap gap-1">{approval.requested_scopes.map((scope) => <span key={scope} className="rounded bg-white px-2 py-1 text-xs text-slate-700">{scope}</span>)}</div><details className="mt-2 rounded-lg bg-white p-2"><summary className="cursor-pointer text-xs font-semibold text-slate-700">安全参数摘要（服务端已脱敏）</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs text-slate-700">{JSON.stringify(approval.arguments_preview ?? {}, null, 2)}</pre></details><p className="mt-2 text-xs text-slate-500">请求于 {formatTime(approval.created_at)}{approval.expires_at ? ` · 到期 ${formatTime(approval.expires_at)}` : ""}</p></div><div className="flex shrink-0 gap-2"><button disabled={!!busyId} onClick={() => void decide(approval, "approve")} className="rounded-lg bg-emerald-700 px-3 py-2 text-sm font-semibold text-white disabled:opacity-40">批准</button><button disabled={!!busyId} onClick={() => void decide(approval, "deny")} className="rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700 disabled:opacity-40">拒绝</button></div></div>
        </li>)}</ul>}
      </section>

      <section className="space-y-3" aria-labelledby="connector-list-heading">
        <div className="flex items-center justify-between"><h3 id="connector-list-heading" className="font-semibold">已登记服务</h3><button disabled={loading} onClick={() => void refresh(true)} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-40">刷新</button></div>
        {loading && connectors.length === 0 ? <div className="rounded-xl bg-slate-50 p-5 text-sm text-slate-600">正在加载服务和权限信息…</div> : connectors.length === 0 ? <div className="rounded-xl border border-dashed border-slate-300 p-5 text-sm text-slate-600">当前案卷尚未登记 MCP 服务。</div> : <div className="space-y-3">{connectors.map((connector) => <article key={connector.id} className="rounded-xl border border-slate-200 p-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h4 className="font-semibold text-slate-900">{connector.name}</h4>
                <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${connectorTone(connector.status)}`}>{connector.status}</span>
                <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs text-slate-700">OAuth: {connector.oauth_status}</span>
              </div>
              <p className="mt-1 break-all text-sm text-slate-600">{connector.transport === "stdio" ? connector.stdio_command : connector.server_url}</p>
              {connector.stdio_case_view && <p className="text-xs text-amber-900">权限包含本案只读导出视图。</p>}
              {connector.transport === "stdio" && <><p className="mt-1 break-all font-mono text-xs text-slate-500">argv: {JSON.stringify(connector.stdio_args || [])}</p><p className="mt-1 break-all font-mono text-xs text-slate-500">environment names: {(connector.stdio_env_names || []).join(", ") || "none"}</p></>}
              <p className="mt-1 text-xs text-slate-500">{connector.transport} · 更新于 {formatTime(connector.updated_at)}</p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button disabled={!!busyId} onClick={() => void discover(connector)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold disabled:opacity-40">
                {busyId === connector.id ? "处理中…" : "发现工具"}
              </button>
              {connector.oauth_status !== "not_required" && connector.oauth_status !== "connected" && (
                <button disabled={!!busyId || !connector.credentials_configured} onClick={() => void authorize(connector)} title={!connector.credentials_configured ? "先在后端配置所需 OAuth 环境变量" : "开始 OAuth 2.0 授权"} className="rounded-lg bg-blue-700 px-3 py-2 text-sm font-semibold text-white disabled:opacity-40">
                  授权 OAuth
                </button>
              )}
              {connector.oauth_status === "connected" && (
                <button disabled={!!busyId} onClick={() => void revokeOAuthToken(connector)} title="撤销 OAuth 凭据，保留连接器和工具配置" className="rounded-lg border border-amber-300 px-3 py-2 text-sm font-semibold text-amber-900 disabled:opacity-40">
                  撤销 OAuth 凭据
                </button>
              )}
              <button disabled={!!busyId} onClick={() => void remove(connector)} className="rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700 disabled:opacity-40">
                {busyId === `delete:${connector.id}` ? "删除中…" : "删除连接器"}
              </button>
            </div>
          </div>
          <div className="mt-3 grid grid-cols-1 gap-3 border-t border-slate-100 pt-3 sm:grid-cols-2"><div><div className="text-xs font-semibold text-slate-500">权限范围</div><div className="mt-1 flex flex-wrap gap-1">{connector.scopes.length ? connector.scopes.map((scope) => <span key={scope} className="rounded bg-slate-100 px-2 py-1 text-xs">{scope}</span>) : <span className="text-sm text-slate-500">没有声明范围</span>}</div></div><div><div className="text-xs font-semibold text-slate-500">{connector.transport === "stdio" ? "OAuth 状态" : "OAuth 环境变量"}</div>{connector.transport === "stdio" ? <p className="mt-1 text-xs text-slate-600">stdio 不支持 OAuth；请使用服务端显式允许的环境变量名传入凭据。</p> : <><p className="mt-1 break-all font-mono text-xs text-slate-700">{connector.oauth_client_id_env || "Client ID: 不需要或未声明"}</p><p className="break-all font-mono text-xs text-slate-700">{connector.oauth_client_secret_env || "Client Secret: 不需要或未声明"}</p><p className={`mt-1 text-xs ${connector.credentials_configured ? "text-emerald-700" : "text-amber-700"}`}>{connector.credentials_configured ? "后端凭据已配置" : "后端凭据尚未配置"}</p></>}</div></div>
          {connector.last_error && <p role="alert" className="mt-3 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-800">{connector.last_error}</p>}
          <div className="mt-3 border-t border-slate-100 pt-3">
            <div className="mb-2 text-xs font-semibold text-slate-500">已发现工具（{connector.tools.length}）</div>
            {connector.tools.length === 0 ? <p className="text-sm text-slate-500">尚未发现工具，请点击“发现工具”。</p> : <ul className="space-y-2">{connector.tools.map((tool) => {
              const toolKey = `${connector.id}:${tool.name}`;
              const botSlug = selectedBot(connector.id, tool.name);
              const assignments = (tool.permissions || []).filter((assignment) => assignment.bot_slug === botSlug && assignment.enabled);
              const canRead = assignments.some((assignment) => assignment.scope === "read");
              const canWrite = assignments.some((assignment) => assignment.scope === "write");
              return <li key={tool.name} className="rounded-lg bg-slate-50 p-3">
                <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between"><span className="font-mono text-sm font-semibold">{tool.name}</span><span className="w-fit rounded bg-slate-100 px-2 py-1 text-xs text-slate-700">Bot 分配单独控制</span></div>
                {tool.description && <p className="mt-1 text-sm text-slate-600">{tool.description}</p>}
                <div className="mt-2 flex flex-wrap gap-1">{tool.scopes.map((scope) => <span key={scope} className="rounded bg-white px-2 py-1 text-xs text-slate-600">MCP scope: {scope}</span>)}</div>
                <details className="mt-2 rounded-lg bg-white p-2"><summary className="cursor-pointer text-xs font-semibold text-slate-700">输入 schema</summary><pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words text-xs">{JSON.stringify(tool.input_schema, null, 2)}</pre></details>
                {agents.length === 0 ? <p className="mt-3 rounded-lg bg-amber-50 p-2 text-sm text-amber-800">没有可分配 Bot。请将案卷内专员列表传入此组件。</p> : <>
                  <label className="mt-3 block text-xs font-semibold text-slate-600">案卷内 Bot<select value={botSlug} onChange={(event) => setSelectedBots((current) => ({ ...current, [toolKey]: event.target.value }))} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">{agents.map((agent) => <option key={agent.slug} value={agent.slug}>{agent.display_name} · {agent.slug}</option>)}</select></label>
                  <div className="mt-2 flex flex-wrap gap-3 text-sm"><label className="flex items-center gap-2"><input type="checkbox" checked={canRead} disabled={!!busyId} onChange={(event) => void changePermission(connector, tool.name, botSlug, "read", event.target.checked)} />允许 read</label><label className="flex items-center gap-2"><input type="checkbox" checked={canWrite} disabled={!!busyId} onChange={(event) => void changePermission(connector, tool.name, botSlug, "write", event.target.checked)} />允许 write（每次都需审批）</label></div>
                  <div className="mt-2 flex flex-wrap gap-1 text-xs"><span className={`rounded px-2 py-1 ${canRead ? "bg-emerald-100 text-emerald-800" : "bg-slate-200 text-slate-600"}`}>{canRead ? "read 已分配" : "read 未分配"}</span><span className={`rounded px-2 py-1 ${canWrite ? "bg-amber-100 text-amber-800" : "bg-slate-200 text-slate-600"}`}>{canWrite ? "write 已分配，执行仍待审批" : "write 未分配"}</span></div>
                  <label className="mt-3 block text-xs font-semibold text-slate-600">工具参数 JSON<textarea value={toolArguments[toolKey] ?? "{}"} onChange={(event) => setToolArguments((current) => ({ ...current, [toolKey]: event.target.value }))} rows={3} spellCheck={false} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-xs" /></label>
                  <button disabled={!!busyId || (!canRead && !canWrite)} onClick={() => void invokeTool(connector, tool.name, botSlug)} className="mt-2 rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold disabled:opacity-40">{busyId === `call:${toolKey}` ? "调用中…" : canWrite ? "提交写入调用（等待审批）" : "调用 read 工具"}</button>
                  {toolResults[toolKey] && <details className="mt-2 rounded-lg bg-white p-2" open><summary className="cursor-pointer text-xs font-semibold text-slate-700">最近调用结果（敏感字段已遮蔽）</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">{toolResults[toolKey]}</pre></details>}
                </>}
              </li>;
            })}</ul>}
          </div>
        </article>)}</div>}
      </section>
    </section>
  );
}
