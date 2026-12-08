"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { archiveAgentMemory, listAgentMemories, reviewAgentMemory } from "@/lib/api";
import type { AgentMemory, AgentState } from "@/lib/types";

type Props = {
  caseId: string;
  agents: AgentState[];
};

function formatDate(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function AgentMemoryPanel({ caseId, agents }: Props) {
  const [memories, setMemories] = useState<AgentMemory[]>([]);
  const [loading, setLoading] = useState(true);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    const next = await listAgentMemories(caseId);
    setMemories(next);
  }, [caseId]);

  useEffect(() => {
    let cancelled = false;
    setMemories([]);
    setLoading(true);
    setError("");
    void listAgentMemories(caseId)
      .then((next) => {
        if (!cancelled) setMemories(next);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Bot 记忆加载失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [caseId]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void refresh().catch(() => undefined);
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const byAgent = useMemo(() => {
    const activeNames = new Map(agents.map((agent) => [agent.slug, agent.display_name]));
    const buckets = new Map<string, AgentMemory[]>();
    for (const memory of memories) {
      const current = buckets.get(memory.agent_slug) ?? [];
      current.push({ ...memory, agent_name: activeNames.get(memory.agent_slug) ?? memory.agent_name });
      buckets.set(memory.agent_slug, current);
    }
    return [...buckets.entries()].map(([slug, rows]) => ({ slug, rows }));
  }, [agents, memories]);

  async function decide(memoryId: string, decision: "approve" | "reject") {
    setPendingId(memoryId);
    setError("");
    try {
      const updated = await reviewAgentMemory(caseId, memoryId, decision);
      setMemories((current) => current.map((memory) => (memory.id === updated.id ? updated : memory)));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "审核 Bot 记忆失败");
    } finally {
      setPendingId(null);
    }
  }

  async function archive(memoryId: string) {
    setPendingId(memoryId);
    setError("");
    try {
      const updated = await archiveAgentMemory(caseId, memoryId);
      setMemories((current) => current.map((memory) => (memory.id === updated.id ? updated : memory)));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "归档 Bot 记忆失败");
    } finally {
      setPendingId(null);
    }
  }

  return (
    <div className="space-y-4">
      <header className="rounded-lg border border-line bg-white p-4">
        <h2 className="text-sm font-semibold text-slate-900">本案 Bot 记忆</h2>
        <p className="mt-1 text-xs leading-5 text-slate-600">
          Bot 可以提交工作连续性笔记。你审核通过后，笔记才会加入该 Bot 后续任务的上下文；每条都只属于当前案件和对应 Bot。
          记忆仅作参考，不能替代证据、事实核验或法规检索。
        </p>
        <p className="mt-1 text-[11px] leading-5 text-slate-500">
          请逐条检查来源和内容。不要批准未经核实的法律结论、账号密码或不必要的个人敏感信息；可以随时归档已启用的记忆。
        </p>
      </header>

      {error && <p className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800" role="alert">{error}</p>}
      {loading ? (
        <p className="rounded-md border border-line bg-white p-5 text-center text-xs text-slate-500">正在加载 Bot 记忆…</p>
      ) : byAgent.length === 0 ? (
        <div className="rounded-md border border-dashed border-slate-300 bg-white p-6 text-center">
          <p className="text-xs font-medium text-slate-700">还没有 Bot 记忆</p>
          <p className="mt-1 text-[11px] text-slate-500">Bot 在任务中提出记忆后，会先出现在待审核列表。</p>
        </div>
      ) : (
        <div className="space-y-3">
          {byAgent.map(({ slug, rows }) => {
            const active = rows.filter((row) => row.status === "approved");
            const candidates = rows.filter((row) => row.status === "candidate");
            const history = rows.filter((row) => !["approved", "candidate"].includes(row.status));
            return (
              <section key={slug} className="rounded-lg border border-line bg-white p-4">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold text-slate-800">{rows[0]?.agent_name ?? slug}</h3>
                  <span className="text-[10px] text-slate-500">{candidates.length} 条待审核 · {active.length} 条已启用</span>
                </div>

                {candidates.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-[11px] font-semibold text-amber-900">待审核</h4>
                    {candidates.map((memory) => (
                      <article key={memory.id} className="rounded-md border border-amber-200 bg-amber-50/60 p-3">
                        <p className="whitespace-pre-wrap break-words text-xs leading-5 text-slate-800">{memory.content}</p>
                        <p className="mt-2 text-[10px] text-slate-500">
                          来源任务：{memory.source_task_kind || "未知"} · 版本 {memory.version} · {formatDate(memory.created_at)}
                        </p>
                        <div className="mt-2 flex flex-wrap justify-end gap-2">
                          <button
                            type="button"
                            disabled={pendingId === memory.id}
                            onClick={() => void decide(memory.id, "reject")}
                            className="min-h-8 rounded border border-slate-300 bg-white px-3 text-[10px] font-medium text-slate-700 disabled:opacity-50"
                          >
                            拒绝
                          </button>
                          <button
                            type="button"
                            disabled={pendingId === memory.id}
                            onClick={() => void decide(memory.id, "approve")}
                            className="min-h-8 rounded bg-navy px-3 text-[10px] font-semibold text-white disabled:opacity-50"
                          >
                            {pendingId === memory.id ? "处理中…" : "审核并启用"}
                          </button>
                        </div>
                      </article>
                    ))}
                  </div>
                )}

                {active.length > 0 && (
                  <div className={`${candidates.length ? "mt-4 border-t border-slate-100 pt-3" : ""} space-y-2`}>
                    <h4 className="text-[11px] font-semibold text-emerald-900">已启用的记忆</h4>
                    {active.map((memory) => (
                      <article key={memory.id} className="flex flex-wrap items-start justify-between gap-3 rounded-md border border-emerald-200 bg-emerald-50/40 p-3">
                        <div className="min-w-0 flex-1">
                          <p className="whitespace-pre-wrap break-words text-xs leading-5 text-slate-800">{memory.content}</p>
                          <p className="mt-2 text-[10px] text-slate-500">
                            用户于 {formatDate(memory.reviewed_at)} 审核 · 来源任务：{memory.source_task_kind || "未知"}
                          </p>
                        </div>
                        <button
                          type="button"
                          disabled={pendingId === memory.id}
                          onClick={() => void archive(memory.id)}
                          className="min-h-8 shrink-0 rounded border border-slate-300 bg-white px-3 text-[10px] font-medium text-slate-700 disabled:opacity-50"
                        >
                          归档
                        </button>
                      </article>
                    ))}
                  </div>
                )}

                {history.length > 0 && (
                  <details className="mt-3 border-t border-slate-100 pt-3">
                    <summary className="cursor-pointer text-[10px] font-medium text-slate-500">查看已拒绝或归档的记录（{history.length}）</summary>
                    <div className="mt-2 space-y-2">
                      {history.map((memory) => (
                        <article key={memory.id} className="rounded border border-slate-200 bg-slate-50 p-3">
                          <p className="whitespace-pre-wrap break-words text-xs leading-5 text-slate-600">{memory.content}</p>
                          <p className="mt-1 text-[10px] text-slate-500">{memory.status === "rejected" ? "已拒绝" : "已归档"} · 版本 {memory.version}</p>
                        </article>
                      ))}
                    </div>
                  </details>
                )}
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
