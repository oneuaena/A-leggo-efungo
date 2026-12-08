"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  completeBotSharedFolderOperation,
  connectBotSharedFolder,
  disconnectBotSharedFolder,
  heartbeatBotSharedFolder,
  pollBotSharedFolder,
  type SharedFolderOperation,
} from "@/lib/workstation-api";

type Props = { caseId: string; botSlug: string; botName?: string };
type BridgeState = { id: string; status: string; write_enabled: boolean };
type PickerWindow = Window & {
  showDirectoryPicker?: (options: { mode: "read" | "readwrite" }) => Promise<FileSystemDirectoryHandle>;
};
type ListedEntry = { name: string; kind: "file" | "directory"; size_bytes?: number };

const MAX_FILE_BYTES = 10 * 1024 * 1024;
const MAX_LIST_ENTRIES = 500;

function messageOf(reason: unknown): string {
  return reason instanceof Error ? reason.message : "浏览器文件桥接操作失败。";
}

function relativeSegments(path: string, allowRoot: boolean): string[] {
  if (typeof path !== "string" || path.length > 4096) throw new Error("相对路径无效或过长。");
  if (path === "" && allowRoot) return [];
  if (!path || path.startsWith("/") || path.endsWith("/")) throw new Error("仅接受非空的相对路径。");
  const segments = path.split("/");
  if (segments.length > 32 || segments.some((segment) =>
    !segment || segment === "." || segment === ".." || /[\\/\u0000-\u001f\u007f]/.test(segment)
  )) {
    throw new Error("路径包含空段、点段、分隔符或控制字符，已拒绝访问。");
  }
  return segments;
}

async function directoryAt(root: FileSystemDirectoryHandle, segments: string[]): Promise<FileSystemDirectoryHandle> {
  let current = root;
  for (const segment of segments) current = await current.getDirectoryHandle(segment);
  return current;
}

async function listDirectory(root: FileSystemDirectoryHandle, segments: string[]): Promise<{ path: string; entries: ListedEntry[]; truncated: boolean }> {
  const directory = await directoryAt(root, segments);
  const entries: ListedEntry[] = [];
  let truncated = false;
  for await (const [name, handle] of directory.entries()) {
    if (entries.length >= MAX_LIST_ENTRIES) {
      truncated = true;
      break;
    }
    if (handle.kind === "file") {
      const file = await (handle as FileSystemFileHandle).getFile();
      entries.push({ name, kind: "file", size_bytes: file.size });
    } else {
      entries.push({ name, kind: "directory" });
    }
  }
  entries.sort((a, b) => a.name.localeCompare(b.name));
  return { path: segments.join("/"), entries, truncated };
}

async function fileAt(root: FileSystemDirectoryHandle, segments: string[]): Promise<FileSystemFileHandle> {
  if (segments.length === 0) throw new Error("read/write 操作必须指定文件路径。");
  const parent = await directoryAt(root, segments.slice(0, -1));
  return parent.getFileHandle(segments[segments.length - 1]);
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, Math.min(offset + chunkSize, bytes.length)));
  }
  return window.btoa(binary);
}

function base64ToBytes(value: string): Uint8Array {
  if (typeof value !== "string" || value.length > Math.ceil(MAX_FILE_BYTES / 3) * 4 + 4) {
    throw new Error("待写入文件超过 10 MiB 限制。");
  }
  let binary: string;
  try {
    binary = window.atob(value);
  } catch {
    throw new Error("待写入文件的 Base64 内容无效。");
  }
  if (binary.length > MAX_FILE_BYTES) throw new Error("待写入文件超过 10 MiB 限制。");
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

async function performOperation(
  root: FileSystemDirectoryHandle,
  operation: SharedFolderOperation,
  writeEnabled: boolean,
): Promise<unknown> {
  if (!operation || typeof operation.id !== "string" || !operation.id || operation.id.length > 200) {
    throw new Error("服务器返回了无效的操作 ID。");
  }
  const segments = relativeSegments(operation.path, operation.operation === "list");
  if (operation.operation === "list") return listDirectory(root, segments);
  if (operation.operation === "read") {
    const file = await (await fileAt(root, segments)).getFile();
    if (file.size > MAX_FILE_BYTES) throw new Error("仅读取 10 MiB 以内的文件。");
    const bytes = new Uint8Array(await file.arrayBuffer());
    return { path: operation.path, size_bytes: file.size, content_base64: bytesToBase64(bytes) };
  }
  if (operation.operation === "write") {
    if (!writeEnabled) throw new Error("此桥接连接为只读；写入未获得用户授权。");
    if (typeof operation.content_base64 !== "string") throw new Error("写入操作缺少 Base64 文件内容。");
    const bytes = base64ToBytes(operation.content_base64);
    const handle = await fileAt(root, segments);
    const writable = await handle.createWritable({ keepExistingData: false });
    try {
      await writable.write(bytes);
      await writable.close();
    } catch (reason) {
      await writable.abort().catch(() => undefined);
      throw reason;
    }
    return { path: operation.path, written_bytes: bytes.byteLength };
  }
  throw new Error(`不支持的文件操作：${String(operation.operation).slice(0, 80)}`);
}

/** Browser granted file bridge scoped to a single case and Bot. */
export function BotSharedFileBridge({ caseId, botSlug, botName }: Props) {
  const [directory, setDirectory] = useState<FileSystemDirectoryHandle | null>(null);
  const [bridge, setBridge] = useState<BridgeState | null>(null);
  const [accessToken, setAccessToken] = useState("");
  const [writeOptIn, setWriteOptIn] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [lastOperation, setLastOperation] = useState("");
  const accessTokenRef = useRef("");
  const disconnectingTokens = useRef(new Set<string>());

  const installConnection = useCallback((
    nextDirectory: FileSystemDirectoryHandle | null,
    nextBridge: BridgeState | null,
    nextToken: string,
  ) => {
    accessTokenRef.current = nextToken;
    setDirectory(nextDirectory);
    setBridge(nextBridge);
    setAccessToken(nextToken);
  }, []);

  const connect = useCallback(async () => {
    const picker = (window as PickerWindow).showDirectoryPicker;
    if (!picker) {
      setError("此浏览器不支持 showDirectoryPicker。请使用支持 File System Access API 的桌面浏览器。未访问或挂载宿主机目录。");
      return;
    }
    setConnecting(true);
    setError("");
    setNotice("");
    try {
      const root = await picker({ mode: writeOptIn ? "readwrite" : "read" });
      const result = await connectBotSharedFolder(caseId, botSlug, {
        write_enabled: writeOptIn,
      });
      if (!result.access_token || !result.bridge?.id) throw new Error("服务器没有返回有效的文件桥接会话。");
      installConnection(root, result.bridge, result.access_token);
      setNotice(`已连接文件夹“${root.name}”。访问范围限于此浏览器授权的文件夹。`);
    } catch (reason) {
      if (reason instanceof DOMException && reason.name === "AbortError") {
        setNotice("已取消目录选择，没有建立文件桥接连接。");
      } else {
        setError(messageOf(reason));
      }
    } finally {
      setConnecting(false);
    }
  }, [botSlug, caseId, installConnection, writeOptIn]);

  const disconnect = useCallback(async (token = accessTokenRef.current, reportError = true) => {
    if (!token || disconnectingTokens.current.has(token)) return;
    disconnectingTokens.current.add(token);
    try {
      await disconnectBotSharedFolder(caseId, botSlug, token);
      if (reportError) setNotice("浏览器文件桥接已断开。");
    } catch (reason) {
      disconnectingTokens.current.delete(token);
      if (reportError) setError(`断开文件桥接失败：${messageOf(reason)}`);
      throw reason;
    }
  }, [botSlug, caseId]);

  const handleOperation = useCallback(async (root: FileSystemDirectoryHandle, operation: SharedFolderOperation, token: string, writeEnabled: boolean) => {
    setLastOperation(`${operation.operation}: ${operation.path || "(根目录)"}`);
    try {
      const result = await performOperation(root, operation, writeEnabled);
      await completeBotSharedFolderOperation(caseId, botSlug, token, operation.id, { ok: true, result });
      setNotice(`已完成 ${operation.operation}：${operation.path || "(根目录)"}`);
    } catch (reason) {
      const errorText = messageOf(reason).slice(0, 1000);
      try {
        await completeBotSharedFolderOperation(caseId, botSlug, token, operation.id, { ok: false, error: errorText });
        setError(`文件操作已拒绝或失败：${errorText}`);
      } catch (completionError) {
        setError(`文件操作失败（${errorText}）；向 Bot 回报失败也未成功：${messageOf(completionError)}`);
      }
    }
  }, [botSlug, caseId]);

  useEffect(() => {
    if (!directory || !bridge || !accessToken) return;
    let active = true;
    let timeout: number | undefined;
    let lastHeartbeat = 0;
    const poll = async () => {
      let delay = 1200;
      try {
        const now = Date.now();
        if (now - lastHeartbeat >= 25_000) {
          await heartbeatBotSharedFolder(caseId, botSlug, accessToken);
          lastHeartbeat = now;
        }
        const { operation } = await pollBotSharedFolder(caseId, botSlug, accessToken);
        if (operation && active) await handleOperation(directory, operation, accessToken, bridge.write_enabled && writeOptIn);
        else if (active) setError("");
      } catch (reason) {
        delay = 5000;
        if (active) setError(`文件桥接轮询失败，将稍后重试：${messageOf(reason)}`);
      }
      if (active) timeout = window.setTimeout(() => void poll(), delay);
    };
    void poll();
    return () => {
      active = false;
      if (timeout !== undefined) window.clearTimeout(timeout);
      void disconnect(accessToken, false).catch(() => undefined);
    };
  }, [accessToken, bridge, botSlug, caseId, directory, disconnect, handleOperation, writeOptIn]);

  async function stopBridge() {
    if (!accessToken) return;
    setDisconnecting(true);
    try {
      await disconnect(accessToken);
      installConnection(null, null, "");
    } catch {
      // Keep the local handle unavailable; the effect cleanup retries the server disconnect.
      installConnection(null, null, "");
    } finally {
      setDisconnecting(false);
    }
  }

  const connected = !!directory && !!bridge && !!accessToken;

  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" aria-label="浏览器文件桥接">
      <header className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h3 className="font-semibold text-slate-900">浏览器文件桥接</h3>
          <p className="mt-1 text-xs leading-relaxed text-slate-600">只通过浏览器目录选择器访问你明确授权的文件夹；不挂载宿主机路径。所有文件请求绑定到当前案卷和 Bot。</p>
        </div>
        {connected && <span className="w-fit rounded-full bg-emerald-100 px-2.5 py-1 text-xs font-semibold text-emerald-800">{bridge.status} · {bridge.write_enabled ? "读写" : "只读"}</span>}
      </header>

      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}</div>}
      {notice && <div role="status" className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-900">{notice}</div>}

      {!connected ? <div className="space-y-3 rounded-lg bg-slate-50 p-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-sm font-medium text-slate-800">{botName || botSlug} · 案卷 {caseId}</p>
            <p className="text-xs text-slate-500">默认只读；写入需明确勾选并由浏览器请求读写目录权限。</p>
          </div>
          <label className="flex items-center gap-2 text-sm font-semibold text-slate-800">
            <input type="checkbox" checked={writeOptIn} disabled={connecting} onChange={(event) => setWriteOptIn(event.target.checked)} />
            允许此 Bot 写入所选文件夹
          </label>
        </div>
        <button type="button" disabled={connecting} onClick={() => void connect()} className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
          {connecting ? "选择并连接中…" : "选择文件夹并连接"}
        </button>
        {typeof window !== "undefined" && !(window as PickerWindow).showDirectoryPicker && <p className="text-xs text-amber-800">当前浏览器不支持目录选择器。请使用支持 File System Access API 的浏览器。</p>}
      </div> : <div className="space-y-3 rounded-lg border border-slate-200 p-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
          <div><p className="text-sm font-semibold text-slate-900">已连接：{directory.name}</p><p className="mt-1 text-xs text-slate-500">桥接 {bridge.id} · {bridge.status} · {bridge.write_enabled ? "用户授权读写" : "只读"} · 正在轮询 Bot 操作并发送心跳</p></div>
          <button type="button" disabled={disconnecting} onClick={() => void stopBridge()} className="w-fit rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700 disabled:opacity-50">{disconnecting ? "断开中…" : "断开桥接"}</button>
        </div>
        {lastOperation && <p className="break-all rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">最近操作：{lastOperation}</p>}
      </div>}
    </section>
  );
}
