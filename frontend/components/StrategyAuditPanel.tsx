"use client";

import React, { useState } from "react";
import { createStrategyRule, rollbackRule, verifyRule } from "@/lib/api";
import type { AuditEntry, StrategyRule } from "@/lib/types";

const STATUS_BADGE: Record<string, string> = {
  verified: "border-emerald-200 bg-emerald-50 text-emerald-800",
  candidate: "border-amber-200 bg-amber-50 text-amber-800",
  rolled_back: "border-slate-200 bg-slate-100 text-slate-500",
};

const STATUS_TEXT: Record<string, string> = {
  verified: "已验证（正在注入后续案件推理）",
  candidate: "候选待审（暂不生效）",
  rolled_back: "已回滚",
};

export function StrategyAuditPanel({
  caseId,
  audit,
  rules,
  onRefresh,
  guard,
}: {
  caseId: string;
  audit: AuditEntry[];
  rules: StrategyRule[];
  onRefresh: () => Promise<void>;
  guard: (work: () => Promise<void>) => Promise<void>;
}) {
  const [showNew, setShowNew] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <section className="rounded-lg border border-line bg-white p-4 shadow-sm">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-[#1f3a5f]">全链路运行审计日志 ({audit.length})</h2>
          <span className="text-[11px] text-slate-500">含工具调用、策略注入、模拟庭审记录</span>
        </div>
        <ul className="max-h-[68vh] space-y-2 overflow-auto pr-1 text-xs">
          {audit.map((item) => {
            const isStrategyApplied = item.action === "strategy_rules_applied";
            return (
              <li
                key={item.id}
                className={`rounded border p-2.5 ${
                  isStrategyApplied ? "border-emerald-200 bg-emerald-50/40" : "border-slate-200 bg-slate-50/40"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-1 text-slate-500">
                  <span className="font-semibold text-slate-800">
                    {item.actor} · {item.action}
                  </span>
                  <span className="font-mono text-[10px]">{item.created_at}</span>
                </div>
                <pre className="mt-1 overflow-x-auto whitespace-pre-wrap font-mono text-[11px] text-slate-700">
                  {JSON.stringify(item.payload, null, 2)}
                </pre>
              </li>
            );
          })}
          {audit.length === 0 && <li className="text-xs text-slate-400">暂无审计事件。</li>}
        </ul>
      </section>

      <section className="rounded-lg border border-line bg-white p-4 shadow-sm">
        <div className="flex items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-[#1f3a5f]">自进化策略审核台</h2>
            <p className="mt-0.5 text-xs text-slate-500">
              候选与已回滚规则绝不会生效；仅人工点击「审核通过」变为已验证的规则会作为团队经验注入后续专员提示。
            </p>
          </div>
          <button
            className="shrink-0 rounded border border-[#1f3a5f]/30 px-2.5 py-1 text-xs font-medium text-[#1f3a5f] hover:bg-slate-50"
            onClick={() => setShowNew((v) => !v)}
          >
            {showNew ? "收起新增" : "手动提报候选策略"}
          </button>
        </div>

        {showNew && (
          <form
            className="mt-3 space-y-2 rounded border border-slate-200 bg-slate-50 p-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (!title.trim() || !body.trim()) return;
              void guard(async () => {
                await createStrategyRule(title.trim(), body.trim(), caseId);
                setTitle("");
                setBody("");
                setShowNew(false);
                await onRefresh();
              });
            }}
          >
            <input
              className="w-full rounded border border-line bg-white px-2.5 py-1 text-xs"
              placeholder="规则标题（如：核对考勤缺失时先核对项目群工单）"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
            <textarea
              rows={3}
              className="w-full rounded border border-line bg-white p-2 text-xs"
              placeholder="规则正文描述（先以候选态保存，经人工审核通过后才参与后续案件分析）"
              value={body}
              onChange={(e) => setBody(e.target.value)}
            />
            <button className="rounded bg-[#1f3a5f] px-3 py-1 text-xs text-white">提交为候选规则</button>
          </form>
        )}

        <div className="mt-3 max-h-[62vh] space-y-2.5 overflow-auto pr-1">
          {rules.map((rule) => (
            <article key={rule.id} className="rounded border border-line bg-white p-3 text-sm">
              <div className="flex items-center justify-between gap-2">
                <span
                  className={`rounded border px-2 py-0.5 text-[10px] font-semibold ${
                    STATUS_BADGE[rule.status] || "border-slate-200 bg-slate-50 text-slate-600"
                  }`}
                >
                  {STATUS_TEXT[rule.status] || rule.status}
                </span>
                <span className="font-mono text-[10px] text-slate-400">{rule.created_at}</span>
              </div>
              <h3 className="mt-1.5 text-xs font-semibold text-slate-900">{rule.title}</h3>
              <p className="mt-1 text-xs leading-relaxed text-slate-600">{rule.body}</p>
              {rule.status === "candidate" && (
                <div className="mt-2 flex gap-2">
                  <button
                    className="rounded border border-emerald-300 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-800 hover:bg-emerald-100"
                    onClick={() =>
                      void guard(async () => {
                        await verifyRule(rule.id);
                        await onRefresh();
                      })
                    }
                  >
                    审核通过（激活）
                  </button>
                  <button
                    className="rounded border border-line px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
                    onClick={() =>
                      void guard(async () => {
                        await rollbackRule(rule.id);
                        await onRefresh();
                      })
                    }
                  >
                    回滚淘汰
                  </button>
                </div>
              )}
              {rule.status === "verified" && (
                <button
                  className="mt-2 rounded border border-rose-200 px-2.5 py-1 text-xs text-rose-700 hover:bg-rose-50"
                  onClick={() =>
                    void guard(async () => {
                      await rollbackRule(rule.id);
                      await onRefresh();
                    })
                  }
                >
                  回滚停用
                </button>
              )}
            </article>
          ))}
          {rules.length === 0 && <p className="text-xs text-slate-400">暂无策略规则记录。</p>}
        </div>
      </section>
    </div>
  );
}
