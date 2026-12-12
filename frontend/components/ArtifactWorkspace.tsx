"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArtifactRequestError,
  getArtifactHistory,
  getArtifactVersion,
  saveArtifactVersion,
  type ArtifactDocumentKind,
  type ArtifactHistory,
  type ArtifactVersion,
} from "@/lib/artifact-api";
import { MarkdownDoc } from "./MarkdownDoc";

import type { ChatMessage } from "@/lib/types";

type Props = {
  statements?: ChatMessage[];
  exportUrl?: string;
  caseId: string;
  documentKind: ArtifactDocumentKind;
  title?: string;
  ready?: boolean;
  draftTemplate?: string;
  onSaved?: () => void;
};

function timestamp(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN");
}

function sourceLabel(source: string): string {
  if (source === "efango_gate") return "Efango 已完成任务产出";
  if (source === "case_snapshot") return "案卷当前文书快照";
  if (source === "evidence_schedule_builder") return "案卷证据目录生成器";
  if (source === "user_edit") return "本机操作者编辑";
  return source;
}

export function ArtifactWorkspace({
  caseId,
  statements,
  exportUrl,
  documentKind,
  title = "文书版本工作区",
  ready = true,
  draftTemplate,
  onSaved,
}: Props) {
  const [history, setHistory] = useState<ArtifactHistory | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<(ArtifactVersion & { content: string }) | null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [diffFrom, setDiffFrom] = useState<number | "">("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const canEdit = ready && documentKind !== "evidence_schedule";

  const refresh = useCallback(async (fromVersion?: number) => {
    setLoading(true);
    setError("");
    try {
      const result = await getArtifactHistory(caseId, documentKind, fromVersion);
      setHistory(result);
      setSelectedVersion(null);
      setEditing(false);
      setDraft(result.current.content);
    } catch (reason) {

      if (draftTemplate && reason instanceof ArtifactRequestError && reason.status === 404) {
        setHistory(null);
        setDraft(draftTemplate);
      } else {
        setError(reason instanceof Error ? reason.message : "无法读取文书版本");
      }
    } finally {
      setLoading(false);
    }
  }, [caseId, documentKind, draftTemplate]);

  useEffect(() => {
    setHistory(null);
    setSelectedVersion(null);
    setEditing(false);
    setDraft("");
    setNotice("");
    setError("");
    if (ready) void refresh();
  }, [caseId, documentKind, ready, refresh]);

  const current = history?.current;
  const visibleContent = useMemo(
    () => selectedVersion?.content ?? current?.content ?? "",
    [current?.content, selectedVersion?.content],
  );

  async function selectVersion(version: number) {
    if (!history) return;
    setError("");
    setNotice("");
    if (version === history.current_version) {
      setSelectedVersion(null);
      setEditing(false);
      return;
    }
    setLoading(true);
    try {
      const result = await getArtifactVersion(caseId, documentKind, version);
      setSelectedVersion(result.version);
      setEditing(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "无法读取历史版本");
    } finally {
      setLoading(false);
    }
  }

  async function save() {
    if ((!history && !draftTemplate) || !canEdit || selectedVersion) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const result = await saveArtifactVersion(
        caseId,
        documentKind,
        history?.current.id ?? null,
        draft,
      );
      setHistory(result);
      setSelectedVersion(null);
      setEditing(false);
      setDraft(result.current.content);
      setDiffFrom(result.diff?.from_version ?? "");
      setNotice("新版本已保存。原文仍保留在版本历史中；当前文书状态为未复核。");
      onSaved?.();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存文书版本失败");
    } finally {
      setSaving(false);
    }
  }

  async function changeDiff(value: string) {
    setDiffFrom(value ? Number(value) : "");
    setError("");
    if (!value) {
      if (history) setHistory({ ...history, diff: null });
      return;
    }
    const from = Number(value);
    setLoading(true);
    try {
      const result = await getArtifactHistory(caseId, documentKind, from);
      setHistory(result);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "无法生成版本差异");
    } finally {
      setLoading(false);
    }
  }

  if (!ready) {
    return (
      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
        <p className="mt-2 text-sm text-slate-600">AI 审查尚未通过，当前文书还没有可版本化的正式草稿。</p>
      </section>
    );
  }

  return (
    <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{title}</h2>
          <p className="mt-1 text-xs text-slate-500">
            每个保存操作会创建不可变的新版本；旧版本保留。版本作者记为本机操作者，身份未经验证。
          </p>
        </div>
        {history && exportUrl && !editing && !selectedVersion &&
          <a className="rounded-lg border px-3 py-2 text-xs" href={exportUrl}>下载 Word 草稿</a>}
        {(history || (draftTemplate && !loading && !error)) && !selectedVersion && canEdit && !editing && (
          <button
            type="button"
            onClick={() => {
              setDraft(history?.current.content ?? draftTemplate ?? "");
              setEditing(true);
              setNotice("");
            }}
            className="min-h-10 rounded-lg bg-[#172b48] px-4 text-xs font-semibold text-white hover:bg-[#243f62]"
          >
            {history ? "编辑当前版本" : "填写草稿"}
          </button>
        )}
        {editing && (
          <div className="flex gap-2">
            <button
              type="button"
              disabled={saving}
              onClick={() => {
                setDraft(history?.current.content ?? "");
                setEditing(false);
              }}
              className="min-h-10 rounded-lg border border-slate-300 px-3 text-xs font-medium text-slate-700 disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="button"
              disabled={saving || draft === history?.current.content}
              onClick={() => void save()}
              className="min-h-10 rounded-lg bg-[#172b48] px-4 text-xs font-semibold text-white disabled:opacity-40"
            >
              {saving ? "正在保存…" : "保存为新版本"}
            </button>
          </div>
        )}
      </header>

      {error && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}</p>}
      {notice && <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{notice}</p>}
      {editing && (
        <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-900">
          保存后当前文书状态会重置为未复核；旧版本的复核历史仍保留，但不适用于新正文。请保留首尾免责声明及当前文书的必填栏目。
        </p>
      )}
      {editing && statements && <StatementPicker statements={statements} draft={draft} onChange={setDraft} />}
      {documentKind === "evidence_schedule" && (
        <p className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs leading-5 text-slate-600">
          证据目录由当前案卷材料生成，工作区只保存和查看真实快照。要改变内容，请先更新案卷材料或事实，再重新打开版本历史。
        </p>
      )}

      {loading && !history ? (
        <p className="py-8 text-center text-sm text-slate-500" role="status">正在读取文书版本…</p>
      ) : history ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_17rem]">
          <div className="min-w-0 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
              <span>
                {selectedVersion ? `历史版本 v${selectedVersion.version}` : `当前版本 v${history.current_version}`}
                {selectedVersion?.version === history.current_version ? " · 当前" : ""}
              </span>
              <span className="break-all">SHA-256 {selectedVersion?.content_hash ?? current?.content_hash}</span>
            </div>
            {editing ? (
              <textarea
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                maxLength={1_000_000}
                aria-label="编辑文书正文"
                className="min-h-[55vh] w-full resize-y rounded-lg border border-slate-300 p-4 font-mono text-xs leading-6 text-slate-800 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/50"
              />
            ) : (
              <div className="min-h-64 overflow-x-auto rounded-lg border border-slate-200 bg-white p-4 sm:p-5">
                <MarkdownDoc content={visibleContent} />
              </div>
            )}
            {history.diff && (
              <section className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                <div className="mb-2 flex flex-wrap justify-between gap-2 text-xs font-medium text-slate-700">
                  <span>v{history.diff.from_version} → v{history.diff.to_version}</span>
                  <span>+{history.diff.additions} / −{history.diff.deletions} 行</span>
                </div>
                <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words text-[11px] leading-5 text-slate-700">{history.diff.unified_diff || "两个版本内容相同。"}</pre>
              </section>
            )}
          </div>

          <aside className="space-y-3">
            <div>
              <label htmlFor="artifact-diff-from" className="mb-1 block text-xs font-semibold text-slate-700">比较版本</label>
              <select
                id="artifact-diff-from"
                value={diffFrom}
                onChange={(event) => void changeDiff(event.target.value)}
                className="min-h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-xs text-slate-800"
              >
                <option value="">不显示差异</option>
                {history.history
                  .filter((item) => item.version !== history.current_version)
                  .map((item) => <option key={item.id} value={item.version}>与 v{item.version} 比较</option>)}
              </select>
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <h3 className="mb-2 text-xs font-semibold text-slate-800">版本历史</h3>
              <ol className="space-y-2">
                {history.history.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => void selectVersion(item.version)}
                      className={`w-full rounded-lg border p-2.5 text-left transition ${
                        (selectedVersion?.version ?? history.current_version) === item.version
                          ? "border-[#526c8d] bg-[#f2f5f9]"
                          : "border-slate-100 hover:bg-slate-50"
                      }`}
                    >
                      <span className="flex items-center justify-between gap-2 text-xs font-semibold text-slate-800">
                        <span>v{item.version}{item.version === history.current_version ? " · 当前" : ""}</span>
                        <span className="font-normal text-slate-500">{item.content_chars.toLocaleString()} 字</span>
                      </span>
                      <span className="mt-1 block text-[10px] leading-4 text-slate-500">{sourceLabel(item.source)} · {item.author}</span>
                      <span className="mt-0.5 block text-[10px] leading-4 text-slate-400">{timestamp(item.created_at)}</span>
                    </button>
                  </li>
                ))}
              </ol>
            </div>
          </aside>
        </div>
      ) : editing ? (
        <textarea aria-label="编辑文书正文" value={draft} onChange={(event) => setDraft(event.target.value)}
          maxLength={1_000_000} className="min-h-[45vh] w-full rounded-lg border border-slate-300 p-4 font-mono text-xs" />
      ) : (
        <p className="py-8 text-center text-sm text-slate-500" role="status">没有可显示的文书版本。</p>
      )}
    </section>
  );
}

function StatementPicker({ statements, draft, onChange }: {
  statements: ChatMessage[]; draft: string; onChange: (value:string) => void;
}) {
  const headings = Array.from(draft.matchAll(/^## (.+)$/gm)).filter(match => match[1] !== "法律依据");
  const [section, setSection] = useState(headings.find(m => m[1].startsWith("事实"))?.[1] || headings[0]?.[1] || "");
  const [text, setText] = useState("");
  const match = headings.find(m => m[1] === section);
  if (!headings.length) return null;
  function append() {
    if (!match || !text.trim()) return;
    const at = match.index! + match[0].length;
    const after = draft.slice(at).replace(/^\s*\[待核验\](?=\s*(?:## |$))/, "");
    const statement = text.trim().replace(/\s+/g, " ");
    onChange(draft.slice(0, at) + "\n\n" + statement + " [待核验]" + after);
    setText("");
  }
  return <div className="grid gap-2 rounded-lg bg-blue-50 p-3 text-sm">
    <label>写入栏目
      <select aria-label="写入栏目" value={section} className="ml-2 rounded p-1" onChange={e => setSection(e.target.value)}>
        {headings.map(m => <option key={m.index}>{m[1]}</option>)}
      </select>
    </label>
    <select aria-label="选取本案陈述" value="" className="min-w-0 max-w-full rounded p-2"
      onChange={e => setText(statements.find(m => m.id === e.target.value)?.body ?? "")}>
      <option value="">从本案聊天中选取你的陈述</option>
      {statements.map(m => <option key={m.id} value={m.id}>{m.body.slice(0,72)}</option>)}
    </select>
    <textarea className="rounded border p-2" value={text} onChange={e => setText(e.currentTarget.value)}
      aria-label="核对拟写入的内容" placeholder="请核对或补充内容，去掉提问和无关信息。" />
    <button className="rounded bg-blue-700 p-2 text-white disabled:opacity-50" disabled={!match || !text.trim()} onClick={append}>
      确认写入{section}
    </button>
    <small>写入后请检查下方正文并保存为新版本。陈述仍需证据核实。</small>
  </div>;
}
