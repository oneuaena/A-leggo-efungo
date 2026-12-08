"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  archiveBotGroup,
  createBotGroup,
  getBotGroupMessages,
  listBotGroups,
  postBotGroupMessage,
  restoreBotGroup,
} from "@/lib/api";
import type { AgentState, BotGroup, BotGroupMessage, BotGroupTask } from "@/lib/types";

type Props = {
  caseId: string;
  agents: AgentState[];
};

const MAX_GROUP_MEMBERS = 6;
const MAX_ACTIVE_GROUPS = 10;

function isUserMessage(message: BotGroupMessage): boolean {
  return message.sender === "user" || message.sender === "system";
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function taskLabel(task: BotGroupTask | undefined, replied: boolean): string {
  if (replied) return "已回复";
  if (!task) return "等待回复";
  if (task.status === "failed") return "执行失败";
  if (task.status === "paused" || task.status === "cancelled" || task.status === "suspended") return "已挂起";
  if (task.status === "done") return "已完成";
  if (task.status === "running") return "正在处理";
  return "排队中";
}

export function BotGroupsPanel({ caseId, agents }: Props) {
  const activeAgents = useMemo(
    () => agents.filter((agent) => agent.status === "active" && !agent.disabled_by),
    [agents],
  );
  const [groups, setGroups] = useState<BotGroup[]>([]);
  const [selectedGroupId, setSelectedGroupId] = useState<string | null>(null);
  const [messages, setMessages] = useState<BotGroupMessage[]>([]);
  const [tasks, setTasks] = useState<BotGroupTask[]>([]);
  const [loadingGroups, setLoadingGroups] = useState(true);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [creating, setCreating] = useState(false);
  const [sending, setSending] = useState(false);
  const [archiveConfirmGroupId, setArchiveConfirmGroupId] = useState<string | null>(null);
  const [archiving, setArchiving] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [groupName, setGroupName] = useState("");
  const [purpose, setPurpose] = useState("");
  const [replyMode, setReplyMode] = useState<"roundtable" | "relay">("roundtable");
  const [initialMessage, setInitialMessage] = useState("");
  const [selectedSlugs, setSelectedSlugs] = useState<string[]>([]);
  const [firstReplySlug, setFirstReplySlug] = useState("");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");

  const selectedGroup = groups.find((group) => group.id === selectedGroupId) ?? null;
  const activeGroupCount = groups.filter((group) => group.status === "active").length;

  const refreshGroups = useCallback(async () => {
    const nextGroups = await listBotGroups(caseId);
    setGroups(nextGroups);
    setSelectedGroupId((current) => {
      if (current && nextGroups.some((group) => group.id === current)) return current;
      return nextGroups[0]?.id ?? null;
    });
    return nextGroups;
  }, [caseId]);

  const refreshMessages = useCallback(async (groupId: string) => {
    const result = await getBotGroupMessages(caseId, groupId);
    setMessages(result.messages);
    setTasks(result.tasks);
  }, [caseId]);

  useEffect(() => {
    let cancelled = false;
    setGroups([]);
    setMessages([]);
    setTasks([]);
    setSelectedGroupId(null);
    setLoadingGroups(true);
    setError("");
    void listBotGroups(caseId)
      .then((nextGroups) => {
        if (cancelled) return;
        setGroups(nextGroups);
        setSelectedGroupId(nextGroups[0]?.id ?? null);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "群聊列表加载失败");
      })
      .finally(() => {
        if (!cancelled) setLoadingGroups(false);
      });
    return () => {
      cancelled = true;
    };
  }, [caseId]);

  // Refresh occasionally so Bot-created groups also appear while this view is open.
  useEffect(() => {
    const timer = window.setInterval(() => {
      void refreshGroups().catch(() => undefined);
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [refreshGroups]);

  useEffect(() => {
    if (!selectedGroupId) {
      setMessages([]);
      setTasks([]);
      return;
    }
    let cancelled = false;
    setLoadingMessages(true);
    void getBotGroupMessages(caseId, selectedGroupId)
      .then((result) => {
        if (cancelled) return;
        setMessages(result.messages);
        setTasks(result.tasks);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "群聊消息加载失败");
      })
      .finally(() => {
        if (!cancelled) setLoadingMessages(false);
      });
    return () => {
      cancelled = true;
    };
  }, [caseId, selectedGroupId]);

  const latestTriggerMessage = useMemo(() => {
    const triggerIds = new Set(tasks.map((task) => task.trigger_message_id));
    return [...messages].reverse().find((message) => triggerIds.has(message.id)) ?? null;
  }, [messages, tasks]);

  const latestWaveTasks = useMemo(
    () => (latestTriggerMessage ? tasks.filter((task) => task.trigger_message_id === latestTriggerMessage.id) : []),
    [latestTriggerMessage, tasks],
  );

  // Keep an open group current even when Bot messages do not start a new reply wave.
  useEffect(() => {
    if (!selectedGroupId || selectedGroup?.status !== "active") return;
    const timer = window.setInterval(() => {
      void refreshMessages(selectedGroupId).catch(() => undefined);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [refreshMessages, selectedGroup?.status, selectedGroupId]);

  function toggleMember(slug: string) {
    if (selectedSlugs.includes(slug)) {
      const next = selectedSlugs.filter((item) => item !== slug);
      setSelectedSlugs(next);
      if (firstReplySlug === slug) setFirstReplySlug(next[0] ?? "");
      return;
    }
    if (selectedSlugs.length >= MAX_GROUP_MEMBERS) return;
    setSelectedSlugs([...selectedSlugs, slug]);
    if (!firstReplySlug) setFirstReplySlug(slug);
  }

  async function submitGroup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const cleanName = groupName.trim();
    const cleanInitialMessage = initialMessage.trim();
    if (!cleanName) {
      setError("请填写群聊名称。");
      return;
    }
    if (selectedSlugs.length < 2 || selectedSlugs.length > MAX_GROUP_MEMBERS) {
      setError("请选择 2 到 6 名活跃 Bot 作为群成员。");
      return;
    }
    if (activeGroupCount >= MAX_ACTIVE_GROUPS) {
      setError("本案已达到 10 个活跃群聊的上限。");
      return;
    }
    setError("");
    setCreating(true);
    try {
      const result = await createBotGroup(caseId, {
        name: cleanName,
        purpose: purpose.trim() || undefined,
        reply_mode: replyMode,
        member_slugs: replyMode === "relay" && firstReplySlug
          ? [firstReplySlug, ...selectedSlugs.filter((slug) => slug !== firstReplySlug)]
          : selectedSlugs,
        initial_message: cleanInitialMessage || undefined,
      });
      setGroups((current) => [result.group, ...current.filter((group) => group.id !== result.group.id)]);
      setSelectedGroupId(result.group.id);
      setMessages(result.initial_message ? [result.initial_message] : []);
      setTasks(result.tasks);
      setGroupName("");
      setPurpose("");
      setReplyMode("roundtable");
      setInitialMessage("");
      setSelectedSlugs([]);
      setFirstReplySlug("");
      setCreateOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "创建群聊失败");
    } finally {
      setCreating(false);
    }
  }

  async function submitMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = draft.trim();
    if (!body || !selectedGroup || selectedGroup.status !== "active") return;
    setSending(true);
    setError("");
    try {
      const result = await postBotGroupMessage(caseId, selectedGroup.id, body);
      setMessages((current) => [...current, result.message]);
      setTasks((current) => [...current, ...result.tasks]);
      setDraft("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "发送群聊消息失败");
    } finally {
      setSending(false);
    }
  }

  async function confirmArchive() {
    if (!selectedGroup || selectedGroup.status !== "active") return;
    setArchiving(true);
    setError("");
    try {
      const updated = await archiveBotGroup(caseId, selectedGroup.id);
      setGroups((current) => current.map((group) => (group.id === updated.id ? updated : group)));
      setArchiveConfirmGroupId(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "归档群聊失败");
    } finally {
      setArchiving(false);
    }
  }

  async function restoreSelectedGroup() {
    if (!selectedGroup || selectedGroup.status !== "archived") return;
    setRestoring(true);
    setError("");
    try {
      const updated = await restoreBotGroup(caseId, selectedGroup.id);
      setGroups((current) => current.map((group) => (group.id === updated.id ? updated : group)));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "恢复群聊失败");
    } finally {
      setRestoring(false);
    }
  }

  function creatorLabel(group: BotGroup): string {
    if (group.created_by === "user") return "你创建";
    const creator = agents.find((agent) => agent.slug === group.created_by.replace(/^agent:/, ""));
    return `${creator?.display_name || group.created_by_name || group.created_by} 创建`;
  }

  return (
    <section className="mx-auto flex max-w-6xl flex-col gap-3" aria-label="Bot 群聊">
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-white px-4 py-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">Bot 群聊</h2>
          <p className="mt-0.5 text-xs text-slate-500">让本案的多个 Bot 在同一讨论中协作、回复并保留记录。</p>
        </div>
        <button
          type="button"
          disabled={activeGroupCount >= MAX_ACTIVE_GROUPS || activeAgents.length < 2}
          onClick={() => {
            setError("");
            setCreateOpen((open) => !open);
          }}
          className="min-h-10 rounded-md bg-navy px-3.5 text-xs font-semibold text-white hover:bg-[#162b47] disabled:cursor-not-allowed disabled:opacity-50"
        >
          {createOpen ? "收起" : "＋ 新建群聊"}
        </button>
      </header>

      {activeGroupCount >= MAX_ACTIVE_GROUPS && (
        <p className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
          本案已达到 10 个活跃群聊上限。归档不再使用的群聊后，可以继续创建；归档历史仍可查看。
        </p>
      )}
      {activeAgents.length < 2 && (
        <p className="rounded-md border border-slate-200 bg-white px-3 py-2 text-xs text-slate-600">
          创建群聊需要至少 2 名本案活跃 Bot。请先在聊天页创建或启用更多 Bot。
        </p>
      )}

      {error && <p className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800" role="alert">{error}</p>}

      {createOpen && (
        <form onSubmit={submitGroup} className="rounded-lg border border-line bg-white p-4">
          <div className="grid gap-3 md:grid-cols-2">
            <label className="text-xs font-medium text-slate-700">
              群聊名称
              <input
                value={groupName}
                onChange={(event) => setGroupName(event.target.value)}
                maxLength={80}
                required
                className="mt-1.5 min-h-10 w-full rounded-md border border-line px-3 text-sm font-normal"
                placeholder="例如：证据与赔偿方案讨论"
              />
            </label>
            <label className="text-xs font-medium text-slate-700">
              讨论目标（可选）
              <input
                value={purpose}
                onChange={(event) => setPurpose(event.target.value)}
                maxLength={500}
                className="mt-1.5 min-h-10 w-full rounded-md border border-line px-3 text-sm font-normal"
                placeholder="描述希望成员共同处理的问题"
              />
            </label>
          </div>
          <label className="mt-3 block text-xs font-medium text-slate-700">
            回复方式
            <select
              value={replyMode}
              onChange={(event) => setReplyMode(event.target.value === "relay" ? "relay" : "roundtable")}
              className="mt-1.5 min-h-10 w-full rounded-md border border-line bg-white px-3 text-sm font-normal"
            >
              <option value="roundtable">全员讨论：每位成员各回复一次</option>
              <option value="relay">接力讨论：先由一位成员回复，可显式移交，最多 3 人</option>
            </select>
            <span className="mt-1 block text-[11px] font-normal leading-5 text-slate-500">
              Bot 的普通发言不会唤醒其他成员；接力模式必须由当前 Bot 明确移交，并受成员去重和轮数上限约束。
            </span>
          </label>
          <fieldset className="mt-3">
            <legend className="text-xs font-medium text-slate-700">选择成员（2–{MAX_GROUP_MEMBERS} 名，最多同时回复 6 个 Bot）</legend>
            <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {activeAgents.map((member) => {
                const checked = selectedSlugs.includes(member.slug);
                const overLimit = !checked && selectedSlugs.length >= MAX_GROUP_MEMBERS;
                return (
                  <label key={member.id} className={`flex min-h-12 cursor-pointer items-center gap-2 rounded-md border px-3 py-2 ${checked ? "border-navy bg-slate-50" : "border-line"} ${overLimit ? "cursor-not-allowed opacity-50" : ""}`}>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={overLimit}
                      onChange={() => toggleMember(member.slug)}
                    />
                    <span className="min-w-0">
                      <span className="block truncate text-xs font-semibold text-slate-800">{member.display_name}</span>
                      <span className="block truncate text-[10px] text-slate-500">{member.role}</span>
                    </span>
                  </label>
                );
              })}
              {activeAgents.length === 0 && <p className="text-xs text-slate-500">本案还没有活跃 Bot。</p>}
            </div>
            <p className="mt-1.5 text-[11px] text-slate-500">已选 {selectedSlugs.length}/{MAX_GROUP_MEMBERS} 名；群聊成员来自当前案件的活跃 Bot。</p>
          </fieldset>
          {replyMode === "relay" && selectedSlugs.length >= 2 && (
            <label className="mt-3 block text-xs font-medium text-slate-700">
              第一位回复成员
              <select
                value={firstReplySlug}
                onChange={(event) => setFirstReplySlug(event.target.value)}
                className="mt-1.5 min-h-10 w-full rounded-md border border-line bg-white px-3 text-sm font-normal"
              >
                {selectedSlugs.map((slug) => (
                  <option key={slug} value={slug}>{activeAgents.find((agent) => agent.slug === slug)?.display_name ?? slug}</option>
                ))}
              </select>
              <span className="mt-1 block text-[11px] font-normal text-slate-500">如果由 Bot 发起且它被选为第一位，开场消息会交给下一位成员处理。</span>
            </label>
          )}
          <label className="mt-3 block text-xs font-medium text-slate-700">
            开场消息（可选）
            <textarea
              value={initialMessage}
              onChange={(event) => setInitialMessage(event.target.value)}
              rows={3}
              maxLength={4000}
              className="mt-1.5 w-full rounded-md border border-line px-3 py-2 text-sm font-normal"
              placeholder={replyMode === "relay" ? "创建时发送后，先由一名成员回复；后续成员需显式接力。" : "创建时发送后，会为每名成员各安排一轮回复。"}
            />
          </label>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <p className="text-[11px] text-slate-500">本案最多 {MAX_ACTIVE_GROUPS} 个活跃群聊。</p>
            <button
              type="submit"
              disabled={creating || activeAgents.length < 2 || activeGroupCount >= MAX_ACTIVE_GROUPS}
              className="min-h-10 rounded-md bg-navy px-4 text-xs font-semibold text-white disabled:opacity-50"
            >
              {creating ? "正在创建…" : "创建群聊"}
            </button>
          </div>
        </form>
      )}

      <div className="grid min-h-[460px] gap-3 lg:grid-cols-[minmax(240px,0.34fr)_minmax(0,1fr)]">
        <aside className="rounded-lg border border-line bg-white p-3">
          <div className="mb-2 flex items-center justify-between px-1">
            <h3 className="text-xs font-semibold text-slate-800">本案群聊</h3>
            <span className="text-[10px] text-slate-500">{groups.length}</span>
          </div>
          {loadingGroups ? (
            <p className="p-3 text-xs text-slate-500">正在加载群聊…</p>
          ) : groups.length === 0 ? (
            <div className="rounded-md border border-dashed border-slate-200 p-4 text-center">
              <p className="text-xs font-medium text-slate-700">还没有群聊</p>
              <p className="mt-1 text-[11px] leading-5 text-slate-500">用户或 Bot 创建的群聊都会列在这里。</p>
            </div>
          ) : (
            <ul className="space-y-1.5">
              {groups.map((group) => {
                const memberNames = group.member_slugs
                  .map((slug) => activeAgents.find((agent) => agent.slug === slug)?.display_name ?? slug)
                  .join("、");
                return (
                  <li key={group.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedGroupId(group.id)}
                      className={`w-full rounded-md border px-3 py-2.5 text-left ${selectedGroupId === group.id ? "border-navy bg-slate-50" : "border-transparent hover:bg-slate-50"}`}
                    >
                      <span className="flex items-start justify-between gap-2">
                        <span className="min-w-0">
                          <span className="block truncate text-xs font-semibold text-slate-800">{group.name}</span>
                          <span className="mt-0.5 block truncate text-[10px] text-slate-500">{group.reply_mode === "relay" ? "接力讨论 · 最多 3 人" : "全员讨论 · 每人一轮"} · {memberNames || "没有成员信息"}</span>
                        </span>
                        <span className="flex shrink-0 flex-col items-end gap-1">
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[9px] text-slate-600">{creatorLabel(group)}</span>
                          {group.status === "archived" && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[9px] text-amber-800">已归档</span>}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </aside>

        <div className="flex min-h-[460px] min-w-0 flex-col rounded-lg border border-line bg-white">
          {!selectedGroup ? (
            <div className="flex flex-1 items-center justify-center p-8 text-center">
              <div>
                <h3 className="text-sm font-semibold text-slate-800">选择或创建一个群聊</h3>
                <p className="mt-1 text-xs text-slate-500">群聊中的消息会为成员 Bot 安排单独的回复任务。</p>
              </div>
            </div>
          ) : (
            <>
              <header className="border-b border-slate-100 px-4 py-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <h3 className="truncate text-sm font-semibold text-slate-900">{selectedGroup.name}</h3>
                    {selectedGroup.purpose && <p className="mt-1 text-xs text-slate-600">{selectedGroup.purpose}</p>}
                  </div>
                  <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
                    <span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] text-slate-600">{creatorLabel(selectedGroup)}</span>
                    <span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] text-slate-600">{selectedGroup.reply_mode === "relay" ? "接力 · 最多 3 人" : "全员一轮"}</span>
                    {selectedGroup.status === "active" ? (
                      <button
                        type="button"
                        onClick={() => {
                          setError("");
                          setArchiveConfirmGroupId(selectedGroup.id);
                        }}
                        className="min-h-8 rounded-md border border-slate-300 px-2.5 text-[10px] font-medium text-slate-700 hover:bg-slate-50"
                      >
                        归档群聊
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={restoring}
                        onClick={() => void restoreSelectedGroup()}
                        className="min-h-8 rounded-md border border-navy/30 px-2.5 text-[10px] font-medium text-navy hover:bg-slate-50 disabled:opacity-50"
                      >
                        {restoring ? "恢复中…" : "恢复群聊"}
                      </button>
                    )}
                  </div>
                </div>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {selectedGroup.member_slugs.map((slug, memberIndex) => {
                    const member = activeAgents.find((agent) => agent.slug === slug);
                    return (
                      <span key={slug} className="rounded border border-line px-2 py-1 text-[10px] text-slate-600">
                        {selectedGroup.reply_mode === "relay" ? `${memberIndex + 1}. ` : ""}{member?.display_name ?? slug}
                      </span>
                    );
                  })}
                </div>
              </header>

              {archiveConfirmGroupId === selectedGroup.id && selectedGroup.status === "active" && (
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 bg-amber-50 px-4 py-2.5" role="alert">
                  <p className="text-[11px] leading-5 text-amber-900">归档后将保留群聊和消息历史，并暂停该群的待处理回复。仍要归档吗？</p>
                  <div className="flex shrink-0 gap-2">
                    <button
                      type="button"
                      disabled={archiving}
                      onClick={() => setArchiveConfirmGroupId(null)}
                      className="min-h-8 rounded-md border border-amber-300 px-2.5 text-[10px] font-medium text-amber-900 disabled:opacity-50"
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      disabled={archiving}
                      onClick={() => void confirmArchive()}
                      className="min-h-8 rounded-md bg-amber-800 px-2.5 text-[10px] font-semibold text-white disabled:opacity-50"
                    >
                      {archiving ? "正在归档…" : "确认归档"}
                    </button>
                  </div>
                </div>
              )}

              {selectedGroup.status === "archived" && (
                <div className="border-b border-amber-200 bg-amber-50 px-4 py-2.5 text-[11px] leading-5 text-amber-900">
                  此群聊已归档。历史记录仍可查看；未完成的旧回复不会自动恢复。恢复后可以发送新消息继续讨论。
                </div>
              )}

              {selectedGroup.status === "active" && latestTriggerMessage && latestWaveTasks.length > 0 && (
                <section className="border-b border-slate-100 bg-slate-50/70 px-4 py-3" aria-label="成员回复进度">
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <h4 className="text-[11px] font-semibold text-slate-700">{selectedGroup.reply_mode === "relay" ? "接力回复进度" : "本轮回复进度"}</h4>
                    <span className="text-[10px] text-slate-500">{latestWaveTasks.filter((task) => ["done", "failed", "suspended"].includes(task.status)).length}/{latestWaveTasks.length} 项已结束</span>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                    {selectedGroup.member_slugs.map((slug) => {
                      const member = agents.find((agent) => agent.slug === slug);
                      const task = latestWaveTasks.find((item) => item.agent_id === slug);
                      const replied = Boolean(task?.reply_message_id || messages.some((message) => message.sender === slug && message.addresses_message_id === latestTriggerMessage?.id));
                      const creatorDidNotReply = selectedGroup.created_by === slug && latestTriggerMessage.sender === slug;
                      const missingInactiveMember = !task && !activeAgents.some((agent) => agent.slug === slug);
                      const finished = task && ["done", "failed", "suspended"].includes(task.status);
                      const progress = Math.min(100, Math.max(0, task?.progress ?? 0));
                      const status = replied
                        ? "已回复"
                        : creatorDidNotReply
                          ? "Bot 发起"
                          : missingInactiveMember
                            ? "成员已停用"
                            : task
                              ? taskLabel(task, replied)
                              : selectedGroup.reply_mode === "relay"
                                ? "未参与接力"
                                : "等待回复";
                      return (
                        <div key={slug} className="rounded border border-slate-200 bg-white px-2.5 py-2">
                          <div className="flex items-center justify-between gap-2 text-[10px]">
                            <span className="truncate font-medium text-slate-700">{member?.display_name ?? slug}</span>
                            <span className={task?.status === "failed" ? "text-rose-700" : replied ? "text-emerald-700" : "text-slate-500"}>{status}</span>
                          </div>
                          <div className="mt-1.5 h-1 rounded bg-slate-100">
                            <div
                              className={`h-1 rounded transition-all ${task?.status === "failed" ? "bg-rose-400" : replied || task?.status === "done" ? "bg-emerald-500" : finished || creatorDidNotReply || missingInactiveMember || (!task && selectedGroup.reply_mode === "relay") ? "bg-slate-300" : "bg-navy"}`}
                              style={{ width: `${!task && selectedGroup.reply_mode === "relay" ? 0 : replied || creatorDidNotReply || missingInactiveMember ? 100 : progress}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              )}

              <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
                {loadingMessages && messages.length === 0 && <p className="py-6 text-center text-xs text-slate-500">正在加载消息…</p>}
                {!loadingMessages && messages.length === 0 && <p className="rounded-md border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">群聊尚无消息，可以发送第一条讨论内容。</p>}
                {messages.map((message) => {
                  const sender = message.sender === "user" ? "你" : message.sender_name || agents.find((agent) => agent.slug === message.sender)?.display_name || message.sender;
                  const userMessage = isUserMessage(message);
                  return (
                    <article key={message.id} className={`max-w-[92%] rounded-lg border p-3 text-sm ${userMessage ? "ml-auto border-navy/20 bg-slate-50" : "border-line bg-white"}`}>
                      <div className="mb-1 flex flex-wrap items-center gap-2 text-[10px] text-slate-500">
                        <span className="font-semibold text-slate-700">{sender}</span>
                        <time>{formatDate(message.created_at)}</time>
                      </div>
                      <p className="whitespace-pre-wrap break-words leading-relaxed text-slate-800">{message.body}</p>
                    </article>
                  );
                })}
              </div>

              <form onSubmit={submitMessage} className="flex gap-2 border-t border-slate-100 p-3">
                <textarea
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  maxLength={4000}
                  rows={2}
                  aria-label="群聊消息"
                  disabled={selectedGroup.status !== "active"}
                  placeholder={selectedGroup.status === "active" ? `发消息给 ${selectedGroup.member_slugs.length} 名成员…` : "群聊已归档，仅可查看历史记录。"}
                  className="min-h-10 min-w-0 flex-1 resize-y rounded-md border border-line px-3 py-2 text-sm disabled:bg-slate-100 disabled:text-slate-500"
                />
                <button
                  type="submit"
                  disabled={selectedGroup.status !== "active" || sending || !draft.trim()}
                  className="self-end rounded-md bg-navy px-4 py-2 text-xs font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {sending ? "发送中…" : "发送"}
                </button>
              </form>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
