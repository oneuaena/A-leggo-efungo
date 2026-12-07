"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import type { ChatMessage } from "@/lib/types";
import { MarkdownDoc } from "./MarkdownDoc";
import { LocalFileRelay } from "./LocalFileRelay";

export type GrokBotAgentOption = {
  slug: string;
  displayName: string;
  role?: string;
};

export type GrokBotSkillOption = {
  slug: string;
  name: string;
  description?: string;
};

export type GrokBotTemplateOption = {
  slug: string;
  name: string;
  role: string;
};

export type GrokBotViewProps = {
  caseTitle?: string;
  messages: ChatMessage[];
  draft: string;
  setDraft: (value: string) => void;
  onSubmit: () => void;
  pending?: boolean;
  streamingText?: string;
  error?: string | null;
  agents: GrokBotAgentOption[];
  skills: GrokBotSkillOption[];
  onFiles: (files: File[]) => void | Promise<void>;
  fileUploadStatus?: string;
  routineSummary?: string;
  templates: GrokBotTemplateOption[];
  hasCase?: boolean;
  modelReady?: boolean;
  streamingAgentName?: string;
  onCreateBot: (slug: string) => void | Promise<void>;
  onManageRoutines: () => void;
  onOpenWorkbench: () => void;
};

type Completion =
  | { kind: "agent"; from: number; to: number; query: string }
  | { kind: "skill"; from: number; to: number; query: string }
  | null;

function findCompletion(value: string, cursor: number): Completion {
  const before = value.slice(0, cursor);
  const at = before.match(/(?:^|\s)@([\w-]*)$/u);
  if (at) {
    const from = before.length - at[1].length - 1;
    return { kind: "agent", from, to: cursor, query: at[1].toLowerCase() };
  }
  const slash = before.match(/^\s*\/([\w-]*)$/u);
  if (slash) {
    const from = before.lastIndexOf("/");
    return { kind: "skill", from, to: cursor, query: slash[1].toLowerCase() };
  }
  return null;
}

function formatTime(value: string): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

export function GrokBotView({
  caseTitle,
  messages,
  draft,
  setDraft,
  onSubmit,
  pending = false,
  streamingText = "",
  error,
  agents,
  skills,
  onFiles,
  fileUploadStatus,
  routineSummary,
  templates,
  hasCase = false,
  modelReady = true,
  streamingAgentName = "Efango",
  onCreateBot,
  onManageRoutines,
  onOpenWorkbench,
}: GrokBotViewProps) {
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const [cursor, setCursor] = useState(draft.length);
  const [dragging, setDragging] = useState(false);
  const [fileError, setFileError] = useState("");
  const completion = useMemo(() => findCompletion(draft, cursor), [draft, cursor]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, streamingText, pending]);

  const filteredAgents = useMemo(() => {
    if (!completion || completion.kind !== "agent") return [];
    const query = completion.query;
    return agents
      .filter((item) => item.slug.toLowerCase().includes(query) || item.displayName.toLowerCase().includes(query))
      .slice(0, 6);
  }, [agents, completion]);

  const filteredSkills = useMemo(() => {
    if (!completion || completion.kind !== "skill") return [];
    const query = completion.query;
    return skills
      .filter((item) => item.slug.toLowerCase().includes(query) || item.name.toLowerCase().includes(query))
      .slice(0, 6);
  }, [completion, skills]);

  function replaceCompletion(value: string) {
    if (!completion) return;
    const next = `${draft.slice(0, completion.from)}${value}${draft.slice(completion.to)}`;
    const nextCursor = completion.from + value.length;
    setDraft(next);
    setCursor(nextCursor);
    requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.setSelectionRange(nextCursor, nextCursor);
    });
  }

  function chooseAgent(agent: GrokBotAgentOption) {
    replaceCompletion(`@${agent.slug} `);
  }

  function chooseSkill(skill: GrokBotSkillOption) {
    replaceCompletion(`/${skill.slug} `);
  }

  async function receiveFiles(files: FileList | File[]) {
    const selected = Array.from(files);
    if (!selected.length) return;
    setFileError("");
    try {
      await onFiles(selected);
    } catch (reason) {
      setFileError(reason instanceof Error ? reason.message : "文件上传失败");
    }
  }

  function submit() {
    if (!draft.trim() || pending) return;
    onSubmit();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#fafbfc] text-slate-900">
      <header className="flex shrink-0 items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3 sm:px-7">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl bg-[#172b48] text-sm font-bold text-white shadow-sm">
            A
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-semibold tracking-tight text-slate-900">A-leggo Bot</h1>
              <span className="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-medium text-emerald-800">
                {modelReady ? "团队在线" : "需要配置模型"}
              </span>
            </div>
            <p className="mt-0.5 truncate text-xs text-slate-500">
              {caseTitle || "从一句话开始，随时转入专业工作台"}
            </p>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={onManageRoutines}
            className="inline-flex items-center gap-1.5 rounded-full border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 shadow-sm transition hover:border-slate-400 hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/40"
            title="管理定时巡检"
          >
            <span aria-hidden="true">◷</span>
            <span className="hidden sm:inline">巡检</span>
          </button>
          <button
            type="button"
            onClick={onOpenWorkbench}
            className="inline-flex items-center gap-2 rounded-full border border-slate-300 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 shadow-sm transition hover:border-slate-400 hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/40"
          >
            <span aria-hidden="true">▦</span>
            <span className="hidden sm:inline">专业工作台</span>
            <span className="sm:hidden">工作台</span>
          </button>
        </div>
      </header>

      <div className="mx-auto grid min-h-0 w-full max-w-[1480px] flex-1 grid-cols-1 lg:grid-cols-[minmax(0,1fr)_280px]">
        <main className="flex min-h-0 min-w-0 flex-col">
          <section
            className="flex-1 overflow-y-auto px-4 py-6 sm:px-8 lg:px-12"
            aria-label="与 A-leggo Bot 对话"
            onDragEnter={(event) => {
              event.preventDefault();
              setDragging(true);
            }}
            onDragOver={(event) => event.preventDefault()}
            onDragLeave={(event) => {
              if (event.currentTarget === event.target) setDragging(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              void receiveFiles(event.dataTransfer.files);
            }}
          >
            {messages.length === 0 && !streamingText && !pending ? (
              <div className="mx-auto flex min-h-[54vh] max-w-2xl flex-col items-center justify-center text-center">
                <div className="mb-5 flex h-16 w-16 items-center justify-center rounded-[22px] bg-[#172b48] text-2xl font-bold text-white shadow-lg shadow-slate-300/50">
                  A
                </div>
                <p className="mb-2 text-xs font-semibold uppercase tracking-[0.18em] text-[#526c8d]">A-leggo Efango</p>
                <h2 className="text-2xl font-semibold tracking-tight text-slate-900 sm:text-3xl">今天想先处理什么？</h2>
                <p className="mt-3 max-w-lg text-sm leading-6 text-slate-500">
                  直接描述你的劳动争议；需要时用 <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs">/</code> 调用技能，或用 <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs">@</code> 找专员协作。
                </p>
                <div className="mt-7 grid w-full max-w-xl gap-2 text-left sm:grid-cols-2">
                  {[
                    "公司拖欠我两个月工资，下一步怎么办？",
                    "帮我整理一下劳动仲裁需要的证据",
                    "我被辞退了，想看看赔偿怎么算",
                    "还有哪些材料需要我补充？",
                  ].map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      onClick={() => {
                        setDraft(prompt);
                        requestAnimationFrame(() => inputRef.current?.focus());
                      }}
                      className="rounded-2xl border border-slate-200 bg-white px-4 py-3 text-left text-xs leading-5 text-slate-600 shadow-sm transition hover:border-slate-300 hover:bg-slate-50 hover:text-slate-900"
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="mx-auto max-w-3xl space-y-6">
                {messages.map((message) => {
                  const user = message.sender === "user";
                  const sender = user ? "你" : message.sender_name || "Efango";
                  return (
                    <article key={message.id} className={`flex gap-3 ${user ? "flex-row-reverse" : ""}`}>
                      <div
                        className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl text-[11px] font-bold ${
                          user ? "bg-slate-200 text-slate-700" : "bg-[#172b48] text-white"
                        }`}
                        aria-hidden="true"
                      >
                        {user ? "你" : sender.slice(0, 1)}
                      </div>
                      <div className={`min-w-0 max-w-[88%] ${user ? "text-right" : ""}`}>
                        <div className={`mb-1.5 flex items-center gap-2 text-[11px] text-slate-500 ${user ? "justify-end" : ""}`}>
                          <span className="font-semibold text-slate-700">{sender}</span>
                          {message.proactive && (
                            <span className="rounded-full bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-800">主动提醒</span>
                          )}
                          <time>{formatTime(message.created_at)}</time>
                        </div>
                        {user ? (
                          <div className="inline-block rounded-2xl rounded-tr-md bg-[#e9eef5] px-4 py-3 text-left text-sm leading-6 text-slate-800">
                            <p className="whitespace-pre-wrap break-words">{message.body}</p>
                          </div>
                        ) : (
                          <div className="rounded-2xl rounded-tl-md border border-slate-200 bg-white px-4 py-3 text-left text-sm leading-6 shadow-sm">
                            <MarkdownDoc content={message.body} />
                          </div>
                        )}
                      </div>
                    </article>
                  );
                })}
                {(pending || streamingText) && (
                  <article className="flex gap-3" aria-live="polite">
                    <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-[#172b48] text-[11px] font-bold text-white">
                      A
                    </div>
                    <div className="min-w-0 max-w-[88%] flex-1">
                      <div className="mb-1.5 text-[11px] font-semibold text-slate-700">{streamingAgentName}</div>
                      <div className="rounded-2xl rounded-tl-md border border-slate-200 bg-white px-4 py-3 text-sm leading-6 shadow-sm">
                        {streamingText ? (
                          <>
                            <MarkdownDoc content={streamingText} />
                            <span className="ml-1 inline-block h-4 w-1 animate-pulse rounded bg-[#526c8d] align-middle" />
                          </>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 text-slate-500">
                            <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400 [animation-delay:-0.2s]" />
                            <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400 [animation-delay:-0.1s]" />
                            <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400" />
                            正在整理思路…
                          </span>
                        )}
                      </div>
                    </div>
                  </article>
                )}
                <div ref={bottomRef} />
              </div>
            )}
            {dragging && (
              <div className="pointer-events-none fixed inset-5 z-20 flex items-center justify-center rounded-3xl border-2 border-dashed border-[#526c8d] bg-white/90 text-center shadow-xl">
                <div>
                  <div className="text-3xl" aria-hidden="true">⇧</div>
                  <p className="mt-2 font-semibold text-slate-800">松开以上传到当前案卷</p>
                  <p className="mt-1 text-xs text-slate-500">仅处理你明确选择的文件</p>
                </div>
              </div>
            )}
          </section>

          <footer className="shrink-0 px-3 pb-3 sm:px-8 sm:pb-5 lg:px-12">
            <div className="mx-auto max-w-3xl">
              {completion?.kind === "agent" && filteredAgents.length > 0 && (
                <div className="mb-2 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-lg" role="listbox" aria-label="选择专员">
                  <p className="border-b border-slate-100 px-3 py-2 text-[10px] font-semibold uppercase tracking-wider text-slate-400">选择专员</p>
                  {filteredAgents.map((agent) => (
                    <button
                      key={agent.slug}
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => chooseAgent(agent)}
                      className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-slate-50"
                    >
                      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[#edf1f6] text-xs font-bold text-[#314d70]">{agent.displayName.slice(0, 1)}</span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-xs font-semibold text-slate-800">{agent.displayName}</span>
                        <span className="block truncate text-[10px] text-slate-500">@{agent.slug}{agent.role ? ` · ${agent.role}` : ""}</span>
                      </span>
                    </button>
                  ))}
                </div>
              )}
              {completion?.kind === "skill" && filteredSkills.length > 0 && (
                <div className="mb-2 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-lg" role="listbox" aria-label="选择快捷技能">
                  <p className="border-b border-slate-100 px-3 py-2 text-[10px] font-semibold uppercase tracking-wider text-slate-400">快捷技能</p>
                  {filteredSkills.map((skill) => (
                    <button
                      key={skill.slug}
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => chooseSkill(skill)}
                      className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-slate-50"
                    >
                      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-indigo-50 text-xs font-bold text-indigo-700">/</span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-xs font-semibold text-slate-800">/{skill.slug} · {skill.name}</span>
                        {skill.description && <span className="block truncate text-[10px] text-slate-500">{skill.description}</span>}
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {(error || fileError || fileUploadStatus) && (
                <div className={`mb-2 rounded-xl border px-3 py-2 text-xs ${error || fileError ? "border-rose-200 bg-rose-50 text-rose-800" : "border-slate-200 bg-white text-slate-600"}`} role="status">
                  {error || fileError || fileUploadStatus}
                </div>
              )}
              <div className="rounded-[24px] border border-slate-300 bg-white p-2 shadow-[0_12px_38px_rgba(22,42,68,0.08)] transition focus-within:border-[#8299b6] focus-within:ring-4 focus-within:ring-[#526c8d]/10">
                <textarea
                  ref={inputRef}
                  value={draft}
                  onChange={(event) => {
                    setDraft(event.target.value);
                    setCursor(event.target.selectionStart);
                  }}
                  onSelect={(event) => setCursor(event.currentTarget.selectionStart)}
                  onClick={(event) => setCursor(event.currentTarget.selectionStart)}
                  onKeyUp={(event) => setCursor(event.currentTarget.selectionStart)}
                  onKeyDown={handleKeyDown}
                  placeholder="告诉 Efango 你遇到的情况… 输入 / 选择技能，@ 点名专员"
                  rows={Math.min(5, Math.max(2, draft.split("\n").length))}
                  className="max-h-40 min-h-[58px] w-full resize-y border-0 bg-transparent px-3 py-2 text-sm leading-6 text-slate-800 outline-none placeholder:text-slate-400 focus:ring-0"
                  aria-label="发送消息给 Efango"
                  disabled={pending}
                />
                <div className="flex items-center justify-between gap-2 px-1 pb-0.5">
                  <div className="flex min-w-0 items-center gap-1.5">
                    <input
                      ref={fileRef}
                      type="file"
                      multiple
                        accept=".md,.txt,.pdf,.docx,.xlsx,.csv,.tsv,.json"
                      className="hidden"
                      onChange={(event) => {
                        if (event.target.files) void receiveFiles(event.target.files);
                        event.currentTarget.value = "";
                      }}
                    />
                    <button
                      type="button"
                      onClick={() => fileRef.current?.click()}
                      disabled={pending}
                      className="inline-flex items-center gap-1.5 rounded-full px-3 py-2 text-xs font-medium text-slate-600 transition hover:bg-slate-100 disabled:opacity-40"
                      title="从你的电脑选择文件并上传到当前案卷"
                    >
                      <span className="text-base leading-none" aria-hidden="true">＋</span>
                      <span>添加文件</span>
                    </button>
                    <span className="hidden truncate text-[10px] text-slate-400 sm:inline">PDF、Word、Excel 和文本</span>
                  </div>
                  <button
                    type="button"
                    onClick={submit}
                    disabled={!draft.trim() || pending}
                    className="inline-flex h-9 shrink-0 items-center gap-2 rounded-full bg-[#172b48] px-4 text-xs font-semibold text-white transition hover:bg-[#243f62] disabled:cursor-not-allowed disabled:bg-slate-300"
                    aria-label="发送消息"
                  >
                    {pending ? "处理中" : "发送"}
                    {!pending && <span aria-hidden="true">↑</span>}
                  </button>
                </div>
              </div>
              <p className="mt-2 text-center text-[10px] leading-4 text-slate-400">
                AI 法律辅助仅供参考，正式提交前建议由执业律师复核。Enter 发送 · Shift+Enter 换行
              </p>
            </div>
          </footer>
        </main>

        <aside className="hidden min-h-0 flex-col gap-3 border-l border-slate-200 bg-white/70 p-4 lg:flex">
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-xs font-semibold text-slate-800">定时巡检</p>
                <p className="mt-1 text-[11px] leading-5 text-slate-500">应用运行期间，定期检查案卷状态并提醒你。</p>
              </div>
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-indigo-50 text-sm text-indigo-700" aria-hidden="true">◷</span>
            </div>
            <p className="mt-3 rounded-xl bg-slate-50 px-3 py-2 text-[11px] leading-5 text-slate-600">
              {routineSummary || "尚未启用巡检任务"}
            </p>
            <button type="button" onClick={onManageRoutines} className="mt-3 w-full rounded-xl border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 transition hover:bg-slate-50">
              管理巡检任务
            </button>
          </div>

          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs font-semibold text-slate-800">协作专员</p>
              <span className="text-[10px] text-slate-400">{agents.length} 位</span>
            </div>
            <div className="mt-3 space-y-2">
              {agents.slice(0, 6).map((agent) => (
                <div key={agent.slug} className="flex items-center gap-2.5 rounded-xl px-1 py-1">
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[#edf1f6] text-[11px] font-bold text-[#314d70]">{agent.displayName.slice(0, 1)}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[11px] font-medium text-slate-700">{agent.displayName}</span>
                    <span className="block truncate text-[10px] text-slate-400">@{agent.slug}</span>
                  </span>
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" title="可用" />
                </div>
              ))}
              {agents.length === 0 && <p className="py-2 text-xs text-slate-400">选择案件后显示可用专员。</p>}
            </div>
            <p className="mt-3 border-t border-slate-100 pt-3 text-[10px] leading-4 text-slate-400">
              输入 @ 可在对话中点名；每位专员按授权范围工作。
            </p>
          </div>

          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs font-semibold text-slate-800">添加协作 Bot</p>
              <span className="text-[10px] text-slate-400">无电脑权限</span>
            </div>
            <div className="mt-2 space-y-2">
              {templates.map((template) => (
                <button
                  key={template.slug}
                  type="button"
                  disabled={!hasCase}
                  onClick={() => void onCreateBot(template.slug)}
                  className="w-full rounded-xl border border-slate-200 px-3 py-2 text-left transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                  title={template.role}
                >
                  <span className="block text-[11px] font-medium text-slate-700">{template.name}</span>
                  <span className="mt-0.5 block truncate text-[10px] text-slate-400">{template.role}</span>
                </button>
              ))}
              {!hasCase && <p className="text-[10px] text-slate-400">发送第一句话后即可添加。</p>}
            </div>
          </div>

          <div className="mt-auto rounded-2xl border border-[#dbe3ed] bg-[#f2f5f9] p-4">
            <div className="flex items-center gap-2 text-xs font-semibold text-[#263f5f]">
              <span aria-hidden="true">⇧</span> 文件由你来中转
            </div>
            <p className="mt-2 text-[11px] leading-5 text-slate-600">
              文件由浏览器在你的电脑和本案之间中转。只有你选取的材料会上传，Bot 不会自行浏览本地文件。
            </p>
            <div className="mt-3">
              <LocalFileRelay onFiles={onFiles} disabled={pending || !hasCase} status={fileUploadStatus} />
            </div>
          </div>
        </aside>
      </div>
    </div>
  );
}
