"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  controlBotComputer,
  deleteBotFile,
  downloadBotFile,
  executeBotCommand,
  getBotCommandJob,
  getBotComputer,
  listBotFiles,
  setBotComputerTools,
  streamBotCommand,
  uploadBotFile,
  type CommandJob,
  type CommandStreamUpdate,
  type ComputerFile,
  type ComputerStatus,
} from "@/lib/workstation-api";
import { BotSharedFileBridge } from "./BotSharedFileBridge";

type Props = { caseId: string; botSlug: string; botName?: string };
type CommandDisplay = { job: CommandJob; stdout: string; stderr: string };

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function timeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function appendByOffset(existing: string, delta: string, endOffset: number): string {
  if (!delta) return existing;
  const existingPoints = Array.from(existing);
  const deltaPoints = Array.from(delta);
  const startOffset = Math.max(0, endOffset - deltaPoints.length);
  const alreadyReceived = Math.max(0, existingPoints.length - startOffset);
  if (alreadyReceived >= deltaPoints.length) return existing;
  return existing + deltaPoints.slice(alreadyReceived).join("");
}

function statusTone(status: string): string {
  if (status === "running") return "bg-emerald-100 text-emerald-800";
  if (status === "starting") return "bg-amber-100 text-amber-800";
  if (status === "failed") return "bg-rose-100 text-rose-800";
  return "bg-slate-100 text-slate-700";
}

/** API-backed isolated computer for one case + one Bot. */
export function BotComputerWorkspace({ caseId, botSlug, botName }: Props) {
  const [computer, setComputer] = useState<ComputerStatus | null>(null);
  const [files, setFiles] = useState<ComputerFile[]>([]);
  const [path, setPath] = useState(".");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [executable, setExecutable] = useState("");
  const [argumentsText, setArgumentsText] = useState("");
  const [commandResult, setCommandResult] = useState<CommandDisplay | null>(null);
  const [uploadTarget, setUploadTarget] = useState("");

  const refresh = useCallback(async (showSpinner = false) => {
    if (showSpinner) setLoading(true);
    try {
      const state = await getBotComputer(caseId, botSlug);
      setComputer(state.computer);
      if (state.computer.status === "running") {
        const listing = await listBotFiles(caseId, botSlug, path);
        setFiles(listing.entries);
      } else {
        setFiles([]);
      }
      setError(state.computer.last_error || "");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Bot 电脑状态加载失败");
    } finally {
      if (showSpinner) setLoading(false);
    }
  }, [botSlug, caseId, path]);

  useEffect(() => {
    setComputer(null);
    setFiles([]);
    setCommandResult(null);
    setPath(".");
    setError("");
    setLoading(true);
  }, [caseId, botSlug]);

  useEffect(() => {
    void refresh(true);
  }, [refresh]);

  useEffect(() => {
    const timer = window.setInterval(() => void refresh(), 4000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const segments = useMemo(() => path === "." ? [] : path.split("/").filter(Boolean), [path]);

  async function runControl(action: "start" | "pause" | "resume" | "destroy") {
    if (action === "destroy" && !window.confirm(`销毁 ${botName || botSlug} 的隔离电脑？工作区文件将按运行环境策略处理。`)) return;
    setBusy(action);
    setError("");
    setNotice("");
    try {
      const result = await controlBotComputer(caseId, botSlug, action);
      setComputer(result.computer);
      setNotice(action === "destroy" ? "销毁请求已完成。" : `电脑已${action === "start" ? "启动" : action === "pause" ? "暂停" : "恢复"}。`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "电脑生命周期操作失败");
    } finally {
      setBusy("");
    }
  }

  async function submitCommand(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const command = executable.trim();
    if (!command) return;
    const argv = [command, ...argumentsText.split("\n").map((part) => part.trim()).filter(Boolean)];
    setBusy("exec");
    setError("");
    setNotice("");
    try {
      const started = await executeBotCommand(caseId, botSlug, argv, 60);
      setComputer(started.computer);
      setCommandResult({ job: started.job, stdout: "", stderr: "" });
      const appendUpdate = (update: CommandStreamUpdate) => {
        setCommandResult((current) => {
          if (!current || current.job.id !== update.job.id) return { job: update.job, stdout: update.stdout, stderr: update.stderr };
          const stdout = appendByOffset(current.stdout, update.stdout, update.stdout_offset);
          const stderr = appendByOffset(current.stderr, update.stderr, update.stderr_offset);
          return { job: update.job, stdout, stderr };
        });
      };
      let streamError = "";
      const streamController = new AbortController();
      const streamPromise = streamBotCommand(caseId, botSlug, started.job.id, appendUpdate, streamController.signal).catch((reason: unknown) => {
        if (!streamController.signal.aborted) streamError = reason instanceof Error ? reason.message : "终端输出流已断开";
      });
      const terminalStates = new Set(["succeeded", "completed", "failed", "cancelled", "timed_out", "finished"]);
      const deadline = Date.now() + Math.max(65_000, started.job.timeout_seconds * 1000 + 10_000);
      let finalJob = started.job;
      while (!terminalStates.has(finalJob.status) && Date.now() < deadline) {
        await new Promise((resolve) => window.setTimeout(resolve, 1200));
        finalJob = await getBotCommandJob(caseId, botSlug, started.job.id);
        setCommandResult((current) => current?.job.id === finalJob.id ? { ...current, job: finalJob } : current);
      }
      streamController.abort();
      await streamPromise;
      if (!terminalStates.has(finalJob.status)) setError("命令仍在运行，已停止自动轮询；可稍后刷新状态。");
      else if (streamError) setError(`命令已结束，但输出流中断：${streamError}。状态已从服务器同步。`);
      else if (!finalJob.error) setError("");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "命令执行失败");
    } finally {
      setBusy("");
    }
  }

  async function toggleBotTools(enabled: boolean) {
    setBusy("tools");
    setError("");
    setNotice("");
    try {
      const result = await setBotComputerTools(caseId, botSlug, enabled);
      setComputer(result.computer);
      setNotice(enabled ? "已允许此 Bot 使用隔离电脑工具。" : "已关闭此 Bot 的电脑工具权限。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Bot 电脑工具权限更新失败");
    } finally {
      setBusy("");
    }
  }

  async function submitUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fileControl = form.elements.namedItem("upload") as HTMLInputElement | null;
    const file = fileControl?.files?.[0];
    if (!file) {
      setError("请选择要导入的文件。");
      return;
    }
    const destination = uploadTarget.trim() || (path === "." ? file.name : `${path}/${file.name}`);
    setBusy("upload");
    setError("");
    try {
      await uploadBotFile(caseId, botSlug, file, destination);
      setNotice(`已将 ${file.name} 导入隔离工作区。`);
      fileControl.value = "";
      setUploadTarget("");
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "文件导入失败");
    } finally {
      setBusy("");
    }
  }

  async function openFile(file: ComputerFile) {
    if (file.is_dir) {
      setPath((current) => current === "." ? file.path : `${current}/${file.name}`);
      return;
    }
    setBusy(`download:${file.path}`);
    setError("");
    try {
      const storedFile = await downloadBotFile(caseId, botSlug, file.path);
      const blob = new Blob([storedFile.content], { type: "text/plain;charset=utf-8" });
      const href = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = href;
      anchor.download = file.name;
      anchor.click();
      URL.revokeObjectURL(href);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "文件下载失败");
    } finally {
      setBusy("");
    }
  }

  async function removeFile(file: ComputerFile) {
    if (!window.confirm(`从隔离工作区删除 ${file.path}？`)) return;
    setBusy(`delete:${file.path}`);
    setError("");
    try {
      await deleteBotFile(caseId, botSlug, file.path);
      setNotice(`已删除 ${file.path}。`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "文件删除失败");
    } finally {
      setBusy("");
    }
  }

  const running = computer?.status === "running";
  const paused = computer?.status === "paused";
  const stopped = computer?.status === "stopped" || computer?.status === "destroyed" || computer?.status === "failed";

  return (
    <section className="space-y-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" aria-label="Bot 隔离电脑">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Bot 电脑</p>
          <h2 className="mt-1 text-xl font-semibold text-slate-900">{botName || botSlug} 的隔离工作区</h2>
          <p className="mt-1 break-all text-sm text-slate-500">案卷 {caseId} · Bot {botSlug}</p>
        </div>
        {computer && <span className={`w-fit rounded-full px-3 py-1 text-xs font-semibold ${statusTone(computer.status)}`}>{computer.status}</span>}
      </header>

      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}</div>}
      {notice && <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{notice}</div>}

      {loading && !computer ? (
        <div className="rounded-xl bg-slate-50 p-6 text-sm text-slate-600">正在从服务器读取隔离电脑状态…</div>
      ) : !computer ? (
        <div className="rounded-xl border border-dashed border-slate-300 p-6 text-sm text-slate-600">
          无法读取电脑状态。请检查后端电脑接口及案卷/Bot 标识后重试。
          <button className="ml-2 font-semibold text-blue-700 underline" onClick={() => void refresh(true)}>重试</button>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">隔离驱动</div><div className="mt-1 break-all text-sm font-medium">{computer.driver} · {computer.runtime_mode}</div></div>
            <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">电脑运行位置</div><div className="mt-1 break-all text-sm font-medium">{computer.execution_location === "remote_rootless_docker" ? "独立 SSH 沙盒主机" : computer.execution_location === "local_bubblewrap" ? "应用主机 · bubblewrap 文本沙盒" : computer.execution_location === "local_rootless_docker" ? "应用主机 · rootless Docker" : "尚未选择运行环境"}</div></div>
            <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">Bot 工作区</div><div className="mt-1 break-all text-sm font-medium">{computer.workspace.root || "服务器未报告"}</div></div>
            <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">持久化 · 最近更新</div><div className="mt-1 text-sm font-medium">{computer.persistent ? "是" : "否"} · {timeLabel(computer.updated_at)}</div></div>
          </div>

          <BotSharedFileBridge caseId={caseId} botSlug={botSlug} botName={botName} />

          <div className="flex flex-col gap-2 rounded-xl border border-slate-200 bg-slate-50 p-3 sm:flex-row sm:items-center sm:justify-between"><div><div className="text-sm font-semibold">Bot 电脑工具权限</div><p className="text-xs text-slate-600">开启后，该 Bot 才能通过案卷内授权调用此隔离电脑；手动终端仍由当前操作者控制。</p></div><label className="flex items-center gap-2 text-sm font-semibold"><input type="checkbox" checked={computer.tools_enabled === true} disabled={!running || !!busy} onChange={(event) => void toggleBotTools(event.target.checked)} />{computer.tools_enabled ? "已开启" : "已关闭"}</label></div>

          <div className="flex flex-wrap gap-2 border-b border-slate-100 pb-4">
            {stopped && <button disabled={!!busy} onClick={() => void runControl("start")} className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{busy === "start" ? "启动中…" : "启动"}</button>}
            {running && <button disabled={!!busy} onClick={() => void runControl("pause")} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold disabled:opacity-50">{busy === "pause" ? "暂停中…" : "暂停"}</button>}
            {paused && <button disabled={!!busy} onClick={() => void runControl("resume")} className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{busy === "resume" ? "恢复中…" : "恢复"}</button>}
            {!stopped && <button disabled={!!busy} onClick={() => void runControl("destroy")} className="rounded-lg border border-rose-300 px-4 py-2 text-sm font-semibold text-rose-700 disabled:opacity-50">{busy === "destroy" ? "销毁中…" : "销毁电脑"}</button>}
            <button disabled={loading} onClick={() => void refresh(true)} className="ml-auto rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold disabled:opacity-50">刷新状态</button>
          </div>

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <div className="space-y-3">
              <div className="flex items-center justify-between gap-2"><h3 className="font-semibold">受控命令终端</h3><span className="text-xs text-slate-500">仅提交 argv，不经过 shell</span></div>
              {!running && <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">电脑运行后才能执行命令。</p>}
              <form onSubmit={submitCommand} className="space-y-2 rounded-xl border border-slate-200 p-3">
                <label className="block text-sm font-medium">可执行程序<input value={executable} onChange={(event) => setExecutable(event.target.value)} placeholder="例如 python 或 ls" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm" maxLength={256} /></label>
                <label className="block text-sm font-medium">参数（每行一个参数，不支持 shell 展开）<textarea value={argumentsText} onChange={(event) => setArgumentsText(event.target.value)} rows={3} placeholder={'-la'} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm" maxLength={4000} /></label>
                <p className="text-xs leading-relaxed text-slate-500">仅支持 pwd、ls、cat、head、tail、wc、mkdir、touch、cp、mv、rm、python 和 python3。Python 只运行工作区内脚本；不支持 `-c` 或 shell 展开。Bot 桌面网络按 Bot 隔离并允许访问互联网供浏览器使用，不要在其中保存密码或 API 密钥。</p>
                <button disabled={!running || !!busy || !executable.trim()} className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40">{busy === "exec" ? "执行中…" : "执行"}</button>
              </form>
              {(commandResult || computer.last_error) && <div className="overflow-hidden rounded-xl bg-slate-950 text-slate-100">
                <div className="border-b border-slate-700 px-3 py-2 text-xs text-slate-300">{commandResult ? `${commandResult.job.command_name} · ${commandResult.job.status} · 退出码 ${commandResult.job.exit_code ?? "—"}${commandResult.job.timed_out ? " · 超时" : ""}${commandResult.job.quota_exceeded ? " · 工作区容量超限" : ""}${commandResult.job.output_truncated ? " · 输出已截断" : ""}` : "电脑错误"}</div>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words p-3 text-xs">{commandResult ? [commandResult.stdout, commandResult.stderr && `\n[stderr]\n${commandResult.stderr}`, commandResult.job.error && `\n[状态]\n${commandResult.job.error}`].filter(Boolean).join("\n") || (commandResult.job.status === "running" ? "等待命令输出…" : "(无输出)") : computer.last_error}</pre>
              </div>}
            </div>

            <div className="space-y-3">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div><h3 className="font-semibold">工作区文件</h3><p className="break-all text-xs text-slate-500">当前路径：{path}</p></div>
                <button disabled={path === "."} onClick={() => setPath(segments.length <= 1 ? "." : segments.slice(0, -1).join("/"))} className="w-fit rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40">上一级</button>
              </div>
              <form onSubmit={submitUpload} className="grid grid-cols-1 gap-2 rounded-xl border border-slate-200 p-3 sm:grid-cols-[1fr_auto]">
                <div className="space-y-2"><input aria-label="选择 UTF-8 文本文件（最多 1 MiB）" name="upload" type="file" accept=".txt,.md,.csv,.json,.xml,.html,.css,.js,.ts,.py,.sh,.yaml,.yml,.toml,.log,text/*,application/json,application/xml" className="block w-full text-sm" /><p className="text-xs text-slate-500">仅支持 UTF-8 文本，单文件最多 1 MiB。</p><input value={uploadTarget} onChange={(event) => setUploadTarget(event.target.value)} placeholder={`目标相对路径（默认 ${path === "." ? "文件名" : `${path}/文件名`}）`} className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" /></div>
                <button disabled={!!busy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold disabled:opacity-50">{busy === "upload" ? "导入中…" : "导入文件"}</button>
              </form>
              {files.length === 0 ? <div className="rounded-xl border border-dashed border-slate-300 p-5 text-sm text-slate-500">此目录为空。</div> : <ul className="divide-y divide-slate-100 overflow-hidden rounded-xl border border-slate-200">
                {files.map((file) => <li key={file.path} className="flex min-w-0 items-center gap-2 px-3 py-3">
                  <button onClick={() => void openFile(file)} disabled={!!busy} className="min-w-0 flex-1 text-left disabled:opacity-50"><span className="block truncate text-sm font-medium text-blue-800">{file.is_dir ? "📁 " : "📄 "}{file.name}</span><span className="text-xs text-slate-500">{file.is_dir ? "目录" : formatBytes(file.size_bytes)}</span></button>
                  {!file.is_dir && <button aria-label={`删除 ${file.name}`} disabled={!!busy} onClick={() => void removeFile(file)} className="rounded-md px-2 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-40">删除</button>}
                </li>)}
              </ul>}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
