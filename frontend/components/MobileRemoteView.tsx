"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  exchangePairingCode,
  decideMobileConnectorApproval,
  loadMobileConnectorApprovals,
  loadMobileActions,
  loadMobileCase,
  loadMobileMessages,
  mobileJson,
  refreshMobileSession,
  sendDeviceHeartbeat,
  sendMobileMessage,
  submitMobileAction,
  type MobileAction,
  type MobileCaseSummary,
  type MobileMessage,
  type MobilePairingSession,
  type ConnectorApproval,
} from "@/lib/workstation-api";

const SESSION_KEY = "efango.mobile.remote.session.v1";
type PairPayload = { v: 1; challenge_id: string; pairing_code: string; api_base_url: string };

function decodeBase64Url(value: string): string {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(value.length / 4) * 4, "=");
  const binary = window.atob(normalized);
  const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
  return new TextDecoder().decode(bytes);
}

function readPairPayload(hash: string): PairPayload | null {
  const fragment = hash.replace(/^#/, "");
  let encoded = "";
  if (fragment.startsWith("pair=")) encoded = fragment.slice("pair=".length);
  else if (fragment.startsWith("EFANGO_PAIR_V1:")) encoded = fragment.slice("EFANGO_PAIR_V1:".length);
  if (!encoded) return null;
  try {
    const payload = JSON.parse(decodeBase64Url(encoded)) as PairPayload;
    if (payload.v !== 1 || !payload.challenge_id || !payload.pairing_code || !payload.api_base_url) return null;
    return payload;
  } catch {
    return null;
  }
}

function readStoredSession(): MobilePairingSession | null {
  try {
    const raw = window.sessionStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as MobilePairingSession;
    if (!value.access_token || !value.refresh_token || !value.api_base_url || !value.device?.id) return null;
    return value;
  } catch {
    return null;
  }
}

function timeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function defaultDeviceLabel(): string {
  const agent = navigator.userAgent;
  if (/iPhone|iPad/i.test(agent)) return "iPhone / iPad";
  if (/Android/i.test(agent)) return "Android 手机";
  return "移动设备";
}

function safeError(reason: unknown): string {
  return reason instanceof Error ? reason.message : "远程操作失败，请检查网络后重试。";
}

function sanitizeApprovalPreview(value: unknown, depth = 0, key = ""): unknown {
  if (/token|secret|password|authorization|credential|api[_-]?key|private[_-]?key/i.test(key)) return "[已隐藏]";
  if (depth > 5) return "[嵌套内容已省略]";
  if (Array.isArray(value)) {
    const items = value.slice(0, 20).map((item) => sanitizeApprovalPreview(item, depth + 1));
    if (value.length > 20) items.push("[其余项目已省略]");
    return items;
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).slice(0, 40);
    const sanitized = Object.fromEntries(entries.map(([childKey, childValue]) => [
      childKey,
      sanitizeApprovalPreview(childValue, depth + 1, childKey),
    ]));
    if (Object.keys(value).length > 40) sanitized._preview_note = "其余字段已省略";
    return sanitized;
  }
  if (typeof value === "string") {
    return value
      .replace(/[\u0000-\u001f\u007f]/g, " ")
      .replace(/\bBearer\s+[A-Za-z0-9._~+/-]+=*/gi, "Bearer [已隐藏]")
      .replace(/\b(?:sk|rk|ghp|github_pat|xox[baprs])-[A-Za-z0-9_-]{12,}\b/gi, "[密钥已隐藏]")
      .replace(/\b(?:access[_-]?token|refresh[_-]?token|api[_-]?key|client[_-]?secret|password|authorization)\b\s*[:=]\s*[^\s,;]+/gi, "敏感信息=[已隐藏]")
      .slice(0, 500);
  }
  if (typeof value === "number" || typeof value === "boolean" || value === null) return value;
  return "[不支持的内容已省略]";
}

/** Mobile pairing client: one-use fragment exchange, session token auth, heartbeat, REST + authenticated SSE. */
export function MobileRemoteView() {
  const [session, setSession] = useState<MobilePairingSession | null>(null);
  const sessionRef = useRef<MobilePairingSession | null>(null);
  const [pairPayload, setPairPayload] = useState<PairPayload | null>(null);
  const [pairing, setPairing] = useState(false);
  const [deviceLabel, setDeviceLabel] = useState("");
  const [caseId, setCaseId] = useState("");
  const [caseSummary, setCaseSummary] = useState<MobileCaseSummary | null>(null);
  const [messages, setMessages] = useState<MobileMessage[]>([]);
  const [actions, setActions] = useState<MobileAction[]>([]);
  const [connectorApprovals, setConnectorApprovals] = useState<ConnectorApproval[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [terminalState, setTerminalState] = useState("");
  const [messageDraft, setMessageDraft] = useState("");
  const [actionNotes, setActionNotes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const lastEventId = useRef("");
  const refreshRef = useRef<() => Promise<void>>(async () => undefined);
  const tokenRefreshRef = useRef<Promise<MobilePairingSession> | null>(null);
  const [manualChallengeId, setManualChallengeId] = useState("");
  const [manualPairingCode, setManualPairingCode] = useState("");
  const [manualApiBase, setManualApiBase] = useState("");

  const installSession = useCallback((next: MobilePairingSession | null) => {
    sessionRef.current = next;
    setSession(next);
    if (next) window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(next));
    else window.sessionStorage.removeItem(SESSION_KEY);
  }, []);

  useEffect(() => {
    const payload = readPairPayload(window.location.hash);
    if (window.location.hash) {
      // Pair codes are single-use credentials. Remove them from browser history before any request.
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
    }
    if (payload) {
      setPairPayload(payload);
      const label = defaultDeviceLabel();
      setDeviceLabel(label);
      void exchange(payload, label);
      return;
    }
    setManualApiBase(process.env.NEXT_PUBLIC_API_BASE || window.location.origin);
    installSession(readStoredSession());
  }, [installSession]);

  useEffect(() => {
    if (typeof navigator !== "undefined" && !navigator.onLine) setError("当前设备离线，请连接网络后重试。");
    const onOnline = () => setError("");
    const onOffline = () => setError("当前设备离线，请连接网络后重试。");
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  async function exchange(payload: PairPayload, label: string) {
    setPairing(true);
    setError("");
    try {
      const created = await exchangePairingCode(payload.api_base_url, {
        challenge_id: payload.challenge_id,
        pairing_code: payload.pairing_code,
        label: label.trim() || defaultDeviceLabel(),
      });
      const active = { ...created, api_base_url: payload.api_base_url };
      installSession(active);
      setPairPayload(null);
      setCaseId(active.device.case_ids[0] || "");
      setTerminalState("");
      setNotice("设备已绑定。短效凭据保存在当前浏览器会话中，可随时退出并吊销。");
    } catch (reason) {
      setError(safeError(reason));
    } finally {
      setPairing(false);
    }
  }

  const freshSession = useCallback(async (): Promise<MobilePairingSession> => {
    let current = sessionRef.current;
    if (!current) throw new Error("请先完成手机配对。");
    const expiry = new Date(current.token_expires_at).getTime();
    if (Number.isFinite(expiry) && expiry > Date.now() + 30_000) return current;
    if (!tokenRefreshRef.current) {
      tokenRefreshRef.current = refreshMobileSession(current).then((rotated) => {
        installSession(rotated);
        return rotated;
      }).finally(() => {
        tokenRefreshRef.current = null;
      });
    }
    current = await tokenRefreshRef.current;
    return current;
  }, [installSession]);

  const refreshCaseData = useCallback(async () => {
    const active = sessionRef.current;
    if (!active || !caseId) return;
    setLoading(true);
    try {
      const authorized = await freshSession();
      const scopes = new Set(authorized.device.scopes);
      const [nextCase, nextMessages, nextActions, nextConnectorApprovals] = await Promise.all([
        scopes.has("case:read") ? loadMobileCase(caseId, authorized) : Promise.resolve(null),
        scopes.has("messages:read") ? loadMobileMessages(caseId, authorized) : Promise.resolve([]),
        scopes.has("approvals:read") ? loadMobileActions(caseId, authorized) : Promise.resolve([]),
        scopes.has("approvals:read") ? loadMobileConnectorApprovals(caseId, authorized) : Promise.resolve([]),
      ]);
      setCaseSummary(nextCase);
      setMessages(nextMessages);
      setActions(nextActions);
      setConnectorApprovals(nextConnectorApprovals);
      setError("");
    } catch (reason) {
      setError(safeError(reason));
    } finally {
      setLoading(false);
    }
  }, [caseId, freshSession]);

  useEffect(() => {
    refreshRef.current = refreshCaseData;
  }, [refreshCaseData]);

  useEffect(() => {
    if (!session || !caseId) return;
    void refreshCaseData();
    const timer = window.setInterval(() => void refreshCaseData(), 7000);
    return () => window.clearInterval(timer);
  }, [caseId, refreshCaseData, session]);

  useEffect(() => {
    if (!session || !session.device.scopes.includes("device:heartbeat")) return;
    let active = true;
    const heartbeat = async () => {
      try {
        await sendDeviceHeartbeat(await freshSession());
      } catch (reason) {
        if (active) setError(safeError(reason));
      }
    };
    void heartbeat();
    const timer = window.setInterval(() => void heartbeat(), 25_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [freshSession, session]);

  useEffect(() => {
    if (!session || !caseId || !session.device.scopes.includes("case:read")) return;
    const controller = new AbortController();
    let active = true;
    const stream = async () => {
      while (active) {
        try {
          const authorized = await freshSession();
          const query = lastEventId.current ? `?last_event_id=${encodeURIComponent(lastEventId.current)}` : "";
          const response = await fetch(
            `${authorized.api_base_url.replace(/\/$/, "")}/api/cases/${encodeURIComponent(caseId)}/stream${query}`,
            { headers: { Authorization: `Bearer ${authorized.access_token}`, Accept: "text/event-stream" }, signal: controller.signal },
          );
          if (!response.ok) throw new Error(`活动流连接失败 (${response.status})`);
          if (!response.body) throw new Error("浏览器不支持读取活动流。");
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          let eventData: string[] = [];
          while (active) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split(/\r?\n/);
            buffer = lines.pop() || "";
            for (const line of lines) {
              if (line.startsWith("id:")) lastEventId.current = line.slice(3).trim();
              else if (line.startsWith("data:")) eventData.push(line.slice(5).trimStart());
              else if (line === "") {
                if (eventData.length) {
                  try {
                    const frame = JSON.parse(eventData.join("\n")) as { event_type?: string };
                    if (frame.event_type === "device_revoked") {
                      active = false;
                      setTerminalState("此手机设备已被吊销，远程会话已清除。请在桌面端重新配对后继续。");
                      installSession(null);
                      setCaseId("");
                      setCaseSummary(null);
                      setMessages([]);
                      setActions([]);
                      setConnectorApprovals([]);
                      void reader.cancel();
                    } else if (frame.event_type === "case_deleted") {
                      active = false;
                      setTerminalState("此案卷已删除，远程同步已停止。设备会话仍可用于选择其他已授权案卷。");
                      setCaseId("");
                      setCaseSummary(null);
                      setMessages([]);
                      setActions([]);
                      setConnectorApprovals([]);
                      lastEventId.current = "";
                      void reader.cancel();
                    } else {
                      void refreshRef.current();
                    }
                  } catch {
                    // Ignore malformed event frames; next REST refresh remains authoritative.
                  }
                }
                eventData = [];
                if (!active) break;
              }
            }
          }
          reader.releaseLock();
        } catch (reason) {
          if (active && !controller.signal.aborted) setError(safeError(reason));
        }
        if (active) await new Promise((resolve) => window.setTimeout(resolve, 1200));
      }
    };
    void stream();
    return () => {
      active = false;
      controller.abort();
    };
  }, [caseId, freshSession, installSession, session]);

  async function sendMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = messageDraft.trim();
    if (!body || !session || !caseId) return;
    setBusy("message");
    setError("");
    try {
      const authorized = await freshSession();
      if (!authorized.device.scopes.includes("messages:write")) throw new Error("此设备没有 messages:write 权限。");
      await sendMobileMessage(caseId, body, authorized);
      setMessageDraft("");
      setNotice("消息已发送。");
      await refreshCaseData();
    } catch (reason) {
      setError(safeError(reason));
    } finally {
      setBusy("");
    }
  }

  async function submitAction(action: MobileAction) {
    if (!session || !caseId) return;
    setBusy(action.id);
    setError("");
    try {
      const authorized = await freshSession();
      if (!authorized.device.scopes.includes("approvals:write")) throw new Error("此设备没有 approvals:write 权限。");
      await submitMobileAction(caseId, action.id, actionNotes[action.id] || "", authorized);
      setNotice(`已提交「${action.title}」的处理结果。`);
      await refreshCaseData();
    } catch (reason) {
      setError(safeError(reason));
    } finally {
      setBusy("");
    }
  }

  async function decideConnectorApproval(approval: ConnectorApproval, decision: "approve" | "deny") {
    if (!session || !caseId) return;
    setBusy(approval.id);
    setError("");
    try {
      const authorized = await freshSession();
      if (!authorized.device.scopes.includes("approvals:write")) {
        throw new Error("此设备没有 approvals:write 权限，不能处理连接器审批。");
      }
      await decideMobileConnectorApproval(caseId, approval.id, decision, authorized);
      setNotice(decision === "approve" ? "已批准这次 MCP 写入调用。" : "已拒绝这次 MCP 写入调用。");
      await refreshCaseData();
    } catch (reason) {
      setError(safeError(reason));
    } finally {
      setBusy("");
    }
  }

  async function logout() {
    installSession(null);
    setCaseSummary(null);
    setMessages([]);
    setActions([]);
    setConnectorApprovals([]);
    setCaseId("");
    setNotice("此浏览器的远程会话已清除。若要立即使凭据失效，请在桌面端设备列表中吊销设备。");
  }

  async function startManualPairing(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const payload: PairPayload = {
      v: 1,
      challenge_id: manualChallengeId.trim(),
      pairing_code: manualPairingCode.trim(),
      api_base_url: manualApiBase.trim(),
    };
    setDeviceLabel(defaultDeviceLabel());
    setPairPayload(payload);
    await exchange(payload, defaultDeviceLabel());
  }

  const hasScope = (scope: string) => !!session?.device.scopes.includes(scope);

  return (
    <main className="mx-auto min-h-screen w-full max-w-3xl space-y-4 bg-slate-50 p-3 pb-10 sm:p-6">
      <header className="rounded-2xl bg-slate-900 p-5 text-white shadow-sm sm:p-6">
        <p className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-300">EFango Remote</p>
        <h1 className="mt-1 text-2xl font-semibold">手机远程工作台</h1>
        <p className="mt-2 text-sm text-slate-300">配对后仅访问已授权案卷和权限；所有请求使用 Bearer 请求头，凭据不放进 URL。</p>
      </header>

      {error && <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">{error}</div>}
      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</div>}
      {terminalState && <div role="status" className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950">{terminalState}</div>}

      {!session && pairPayload && <section className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
        <div><h2 className="text-lg font-semibold">确认绑定这台手机</h2><p className="mt-1 break-all text-xs text-slate-500">挑战 {pairPayload.challenge_id}</p></div>
        <label className="block text-sm font-medium">设备名称<input value={deviceLabel} onChange={(event) => setDeviceLabel(event.target.value)} maxLength={80} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" /></label>
        <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">配对码只在本次交换中使用。此网页会先从地址栏清除 fragment，再向 HTTPS API 提交一次性配对凭据。</p>
        <button disabled={pairing} onClick={() => void exchange(pairPayload, deviceLabel)} className="w-full rounded-lg bg-blue-700 px-4 py-3 text-sm font-semibold text-white disabled:opacity-50">{pairing ? "正在绑定…" : "绑定并打开远程工作台"}</button>
      </section>}

      {!session && !pairPayload && <section className="space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <h2 className="font-semibold">打开远程配对</h2>
        <p className="text-sm leading-relaxed text-slate-600">请用桌面端二维码打开页面。也可手动输入一次性 challenge ID 和配对码。生产环境的远程配对和数据通信必须使用 HTTPS（localhost 开发例外）。</p>
        <form onSubmit={startManualPairing} className="space-y-2">
          <label className="block text-sm font-medium">后端 API 地址<input required type="url" value={manualApiBase} onChange={(event) => setManualApiBase(event.target.value)} placeholder="https://your-host.example" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" /></label>
          <label className="block text-sm font-medium">Challenge ID<input required value={manualChallengeId} onChange={(event) => setManualChallengeId(event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono" /></label>
          <label className="block text-sm font-medium">一次性配对码<input required value={manualPairingCode} onChange={(event) => setManualPairingCode(event.target.value)} autoComplete="one-time-code" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono" /></label>
          <button disabled={pairing} className="w-full rounded-lg bg-blue-700 px-4 py-3 text-sm font-semibold text-white disabled:opacity-50">{pairing ? "正在绑定…" : "提交并绑定手机"}</button>
        </form>
      </section>}

      {session && <>
        <section className="flex flex-col gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0"><h2 className="font-semibold">{session.device.label}</h2><p className="break-all text-xs text-slate-500">设备 {session.device.id} · access token 到期 {timeLabel(session.token_expires_at)}</p><div className="mt-2 flex flex-wrap gap-1">{session.device.scopes.map((scope) => <span key={scope} className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-600">{scope}</span>)}</div></div>
          <button onClick={() => void logout()} className="w-fit rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700">退出此设备</button>
        </section>

        <section className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between"><div><h2 className="font-semibold">已授权案卷</h2><p className="text-xs text-slate-500">设备只显示配对时授予的案卷。</p></div><select value={caseId} onChange={(event) => { setCaseId(event.target.value); setTerminalState(""); }} className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm sm:w-auto">{session.device.case_ids.map((id) => <option key={id} value={id}>{id}</option>)}</select></div>
          {!hasScope("case:read") && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">此设备没有 case:read 权限，无法读取案卷状态。</p>}
          {caseSummary && <div className="rounded-xl bg-slate-50 p-3"><h3 className="font-semibold">{caseSummary.title}</h3><p className="mt-1 text-sm text-slate-600">状态：{caseSummary.status}{caseSummary.lifecycle_stage ? ` · ${caseSummary.lifecycle_stage}` : ""}</p>{caseSummary.summary && <p className="mt-2 text-sm text-slate-600">{caseSummary.summary}</p>}<p className="mt-2 text-xs text-slate-500">更新于 {timeLabel(caseSummary.updated_at)}</p></div>}
          {loading && <p className="text-sm text-slate-500">正在同步案卷状态、消息和待办…</p>}
        </section>

        {hasScope("messages:read") && <section className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between"><h2 className="font-semibold">消息</h2><span className="text-xs text-slate-500">自动同步 · SSE + 定时刷新</span></div>
          <div className="max-h-[46vh] space-y-2 overflow-y-auto rounded-xl bg-slate-50 p-3">{messages.length === 0 ? <p className="text-sm text-slate-500">暂无消息。</p> : messages.map((message) => <article key={message.id} className={`max-w-[92%] rounded-xl p-3 text-sm ${message.sender === "user" ? "ml-auto bg-blue-700 text-white" : "bg-white text-slate-800 shadow-sm"}`}><div className="mb-1 flex items-center justify-between gap-3 text-xs opacity-70"><span>{message.sender_name}</span><time>{timeLabel(message.created_at)}</time></div><p className="whitespace-pre-wrap break-words">{message.body}</p></article>)}</div>
          {hasScope("messages:write") ? <form onSubmit={sendMessage} className="space-y-2"><textarea value={messageDraft} onChange={(event) => setMessageDraft(event.target.value)} rows={3} maxLength={12000} placeholder="向案卷专员发送消息…" className="w-full rounded-xl border border-slate-300 px-3 py-2 text-sm" /><button disabled={!!busy || !messageDraft.trim()} className="w-full rounded-lg bg-blue-700 px-4 py-3 text-sm font-semibold text-white disabled:opacity-40">{busy === "message" ? "发送中…" : "发送消息"}</button></form> : <p className="text-xs text-slate-500">此设备没有 messages:write 权限。</p>}
        </section>}

        {hasScope("approvals:read") && <section className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between"><h2 className="font-semibold">待办 / 审批</h2><span className="rounded-full bg-amber-100 px-2.5 py-1 text-xs font-semibold text-amber-800">{actions.filter((action) => action.status === "open").length + connectorApprovals.length}</span></div>
          {actions.length === 0 ? <p className="rounded-lg bg-slate-50 p-3 text-sm text-slate-600">当前没有待办事项。</p> : <ul className="space-y-2">{actions.map((action) => <li key={action.id} className="rounded-xl border border-slate-200 p-3"><div className="flex items-start justify-between gap-2"><h3 className="font-semibold">{action.title}</h3><span className="shrink-0 rounded bg-slate-100 px-2 py-1 text-xs">{action.status}</span></div><p className="mt-2 whitespace-pre-wrap text-sm text-slate-600">{action.detail}</p><p className="mt-2 text-xs text-slate-500">{action.required_kind} · {action.action_kind} · {timeLabel(action.created_at)}</p>{action.status === "open" && hasScope("approvals:write") && <div className="mt-3 space-y-2"><textarea value={actionNotes[action.id] || ""} onChange={(event) => setActionNotes((current) => ({ ...current, [action.id]: event.target.value }))} rows={2} placeholder="补充说明（可选）" className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" /><button disabled={!!busy} onClick={() => void submitAction(action)} className="w-full rounded-lg border border-blue-300 px-3 py-2 text-sm font-semibold text-blue-800 disabled:opacity-40">{busy === action.id ? "提交中…" : "提交此待办"}</button></div>}</li>)}</ul>}
          <div className="space-y-2 border-t border-slate-100 pt-3">
            <div className="flex items-center justify-between gap-2"><h3 className="font-semibold">MCP 写入审批</h3><span className="text-xs text-slate-500">仅当前授权案卷</span></div>
            {connectorApprovals.length === 0 ? <p className="rounded-lg bg-slate-50 p-3 text-sm text-slate-600">没有待处理的 MCP 写入调用。</p> : connectorApprovals.map((approval) => (
              <article key={approval.id} className="space-y-2 rounded-xl border border-amber-200 bg-amber-50/60 p-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0"><h4 className="break-words font-semibold text-slate-900">{approval.connector_name} · {approval.tool_name}</h4><p className="mt-1 text-xs text-slate-600">Bot {approval.bot_slug || "未知"} · {approval.requested_scopes.join(", ") || "write"}</p></div>
                  <time className="text-xs text-slate-500">{timeLabel(approval.created_at)}</time>
                </div>
                <p className="text-sm text-slate-700">{approval.reason || "此 MCP 写入调用等待人工审批。"}</p>
                <details className="rounded-lg bg-white p-2"><summary className="cursor-pointer text-xs font-semibold text-slate-700">查看脱敏参数摘要</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs text-slate-700">{JSON.stringify(sanitizeApprovalPreview(approval.arguments_preview ?? {}), null, 2)}</pre></details>
                {hasScope("approvals:write") ? <div className="flex flex-wrap gap-2"><button disabled={!!busy} onClick={() => void decideConnectorApproval(approval, "approve")} className="rounded-lg bg-emerald-700 px-3 py-2 text-sm font-semibold text-white disabled:opacity-40">{busy === approval.id ? "处理中…" : "批准 MCP 调用"}</button><button disabled={!!busy} onClick={() => void decideConnectorApproval(approval, "deny")} className="rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700 disabled:opacity-40">{busy === approval.id ? "处理中…" : "拒绝"}</button></div> : <p className="rounded-lg bg-slate-100 px-3 py-2 text-xs text-slate-600">此设备只有 approvals:read 权限，可以查看，不能批准或拒绝。</p>}
              </article>
            ))}
          </div>
          {!hasScope("approvals:write") && <p className="text-xs text-slate-500">此设备没有 approvals:write 权限，待办只能查看。</p>}
        </section>}

        <button disabled={loading} onClick={() => void refreshCaseData()} className="w-full rounded-xl border border-slate-300 bg-white px-4 py-3 text-sm font-semibold disabled:opacity-50">{loading ? "同步中…" : "立即同步"}</button>
      </>}
    </main>
  );
}
