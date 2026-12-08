"use client";

import { useMemo } from "react";
import type { StreamEvent } from "@/lib/types";

export type TaskSnapshot = {
  id: string;
  agent: string;
  task_kind: string;
  status: string;
  progress?: number;
  updated_at?: string | null;
};

export type TaskActivityTimelineProps = {
  /** Case-scoped events replayed by the existing SSE stream. */
  events: StreamEvent[];
  /** Optional current task rows from a case task endpoint; never inferred from events. */
  tasks?: TaskSnapshot[];
  className?: string;
  compact?: boolean;
  maxEvents?: number;
  /** Set when SSE reports a replay gap that the host has not backfilled. */
  historyIncomplete?: boolean;
};

type Activity = {
  key: string;
  time: string;
  title: string;
  detail?: string;
  tone: "neutral" | "running" | "success" | "warning" | "failure";
};

const AGENT_LABELS: Record<string, string> = {
  efango: "Efango",
  evidence: "证据专员",
  research: "法规研究专员",
  adversarial: "对抗审查专员",
  review: "审查专员",
};

const TASK_LABELS: Record<string, string> = {
  efango_intake: "案件 intake",
  fact_sorting: "事实整理",
  evidence_analysis: "证据分析",
  legal_research: "法规研究",
  adversarial: "对抗审查",
  review: "质量审查",
  efango_gate: "审查门禁",
  efango_close: "收尾处理",
  specialist_work: "专员任务",
  user_reply: "用户答复",
  group_reply: "群聊回复",
};

const TASK_STATUS: Record<string, { label: string; tone: Activity["tone"] }> = {
  queued: { label: "已排队", tone: "neutral" },
  waiting_dep: { label: "等待前序任务", tone: "neutral" },
  waiting_dependency: { label: "等待前序任务", tone: "neutral" },
  running: { label: "正在执行", tone: "running" },
  done: { label: "已完成", tone: "success" },
  failed: { label: "执行失败", tone: "failure" },
  suspended: { label: "已挂起", tone: "warning" },
  cancelled: { label: "已取消", tone: "warning" },
  stopped: { label: "已停止", tone: "warning" },
};

function labelAgent(value: unknown): string {
  if (typeof value !== "string" || !value.trim()) return "Bot";
  const slug = value.trim().slice(0, 80);
  return AGENT_LABELS[slug] || slug;
}

function labelTask(value: unknown): string {
  if (typeof value !== "string" || !value.trim()) return "任务";
  const kind = value.trim().slice(0, 80);
  return TASK_LABELS[kind] || kind.replaceAll("_", " ");
}

/** Do not render event payloads wholesale. Only short, scrubbed summaries are allowed. */
function safeSummary(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const raw = value.replace(/[\u0000-\u001f\u007f]/g, " ").trim();
  if (!raw || raw.length > 220) return undefined;
  if (/\b(?:raw_text|evidence_body|document_body|full_text)\b/i.test(raw)) return undefined;
  const scrubbed = raw
    .replace(/\bBearer\s+[A-Za-z0-9._~+/-]+=*/gi, "Bearer [已隐藏]")
    .replace(/\b(?:[\w-]*(?:key|token|secret)|password|authorization)\b\s*[:=]\s*[^\s,;]+/gi, "敏感信息=[已隐藏]")
    .replace(/\b(?:sk|rk|ghp|github_pat|xox[baprs])-[A-Za-z0-9_-]{12,}\b/gi, "[密钥已隐藏]")
    .replace(/https?:\/\/[^\s]+/gi, "[链接已隐藏]")
    .replace(/\s+/g, " ");
  return scrubbed.length > 160 ? `${scrubbed.slice(0, 160)}…` : scrubbed;
}

function timestamp(value: unknown): string {
  if (typeof value !== "string" || !value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function eventActivity(event: StreamEvent): Activity | null {
  const payload = event.payload || {};
  const agent = labelAgent(payload.agent);
  const task = labelTask(payload.task_kind);
  const taskId = typeof payload.task_id === "string" ? payload.task_id : "";
  const eventKey = event.id === null ? `${event.event_type}:${event.created_at || ""}` : String(event.id);

  if (event.event_type === "task") {
    const phase = typeof payload.phase === "string" ? payload.phase : "";
    const status = typeof payload.status === "string" ? payload.status : phase;
    const known = TASK_STATUS[status];
    if (phase === "start") {
      return { key: eventKey, time: event.created_at || "", title: `${agent}开始${task}`, tone: "running" };
    }
    if (phase === "end" || known) {
      const current = known || TASK_STATUS[status];
      if (!current) return null;
      const reason = safeSummary(payload.reason);
      return {
        key: eventKey,
        time: event.created_at || "",
        title: `${agent}的${task}${current.label}`,
        detail: reason,
        tone: current.tone,
      };
    }
    if (["queued", "waiting_dep", "waiting_dependency", "suspended", "cancelled", "stopped"].includes(phase)) {
      const current = TASK_STATUS[phase];
      return current ? {
        key: eventKey,
        time: event.created_at || "",
        title: `${agent}的${task}${current.label}`,
        tone: current.tone,
      } : null;
    }
    return null;
  }

  if (event.event_type === "progress") {
    const percent = typeof payload.progress === "number" && Number.isFinite(payload.progress)
      ? Math.max(0, Math.min(100, Math.round(payload.progress)))
      : null;
    return {
      key: eventKey,
      time: event.created_at || "",
      title: percent === null ? `${agent}正在处理${task}` : `${agent}处理${task} · ${percent}%`,
      detail: taskId ? `任务 ${taskId.slice(0, 10)}` : undefined,
      tone: "running",
    };
  }

  if (event.event_type === "tool") {
    const tool = safeSummary(payload.tool)?.slice(0, 80) || "工具";
    const ok = payload.ok === true;
    return {
      key: eventKey,
      time: event.created_at || "",
      title: `${agent}调用 ${tool}`,
      detail: safeSummary(payload.detail),
      tone: ok ? "neutral" : "warning",
    };
  }

  if (event.event_type === "model_status") {
    const stopped = payload.stopped === true;
    return {
      key: eventKey,
      time: event.created_at || "",
      title: stopped ? `${agent}的模型步骤已停止` : `${agent}的模型状态已更新`,
      detail: safeSummary(payload.reason),
      tone: stopped ? "warning" : "neutral",
    };
  }

  return null;
}

function taskActivity(task: TaskSnapshot): Activity {
  const known = TASK_STATUS[task.status] || { label: task.status || "状态未知", tone: "neutral" as const };
  const progress = typeof task.progress === "number" && Number.isFinite(task.progress)
    ? ` · ${Math.max(0, Math.min(100, Math.round(task.progress)))}%`
    : "";
  return {
    key: `current:${task.id}`,
    time: task.updated_at || "",
    title: `${labelAgent(task.agent)}的${labelTask(task.task_kind)}${known.label}${known.tone === "running" ? progress : ""}`,
    detail: `当前状态 · 任务 ${task.id.slice(0, 10)}`,
    tone: known.tone,
  };
}

function toneClasses(tone: Activity["tone"]): string {
  switch (tone) {
    case "running": return "border-blue-200 bg-blue-50 text-blue-800";
    case "success": return "border-emerald-200 bg-emerald-50 text-emerald-800";
    case "warning": return "border-amber-200 bg-amber-50 text-amber-900";
    case "failure": return "border-rose-200 bg-rose-50 text-rose-800";
    default: return "border-slate-200 bg-white text-slate-700";
  }
}

export function TaskActivityTimeline({
  events,
  tasks = [],
  className = "",
  compact = false,
  maxEvents = 80,
  historyIncomplete = false,
}: TaskActivityTimelineProps) {
  const items = useMemo(() => {
    const snapshots = tasks.map(taskActivity);
    const recorded = events
      .filter((event) => event && event.id !== null && ["task", "progress", "tool", "model_status"].includes(event.event_type))
      .map(eventActivity)
      .filter((item): item is Activity => item !== null);
    const unique = new Map<string, Activity>();
    for (const item of [...recorded, ...snapshots]) unique.set(item.key, item);
    return [...unique.values()]
      .sort((a, b) => {
        const first = Date.parse(a.time || "") || 0;
        const second = Date.parse(b.time || "") || 0;
        return second - first || b.key.localeCompare(a.key);
      })
      .slice(0, Math.max(1, Math.min(200, maxEvents)));
  }, [events, tasks, maxEvents]);

  return (
    <section
      className={`min-h-0 rounded-xl border border-slate-200 bg-white ${compact ? "p-3" : "p-4"} ${className}`}
      aria-label="任务活动时间线"
    >
      <div className="mb-3 flex items-center justify-between gap-3">
        <div>
          <h2 className="text-xs font-semibold text-slate-800">任务活动</h2>
          <p className="mt-0.5 text-[10px] text-slate-500">来自本案可回放事件与当前任务状态</p>
        </div>
        <span className="rounded-full bg-slate-100 px-2 py-1 text-[10px] text-slate-500">{items.length} 条</span>
      </div>

      {historyIncomplete && (
        <p className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[10px] leading-4 text-amber-900" role="status">
          活动历史回放不完整；此处只显示已收到的事件，未回放的步骤不会被补造。
        </p>
      )}

      {items.length === 0 ? (
        <p className="rounded-lg border border-dashed border-slate-200 px-3 py-4 text-center text-xs text-slate-500">
          尚无可回放的任务活动记录。
        </p>
      ) : (
        <ol className={`space-y-2 overflow-y-auto ${compact ? "max-h-64" : "max-h-[min(60vh,34rem)]"}`}>
          {items.map((item) => (
            <li key={item.key} className={`rounded-lg border px-3 py-2 ${toneClasses(item.tone)}`}>
              <div className="flex items-start justify-between gap-2">
                <p className="min-w-0 text-[11px] font-medium leading-4">{item.title}</p>
                {timestamp(item.time) && (
                  <time className="shrink-0 text-[9px] opacity-70" dateTime={item.time}>
                    {timestamp(item.time)}
                  </time>
                )}
              </div>
              {item.detail && <p className="mt-1 break-words text-[10px] leading-4 opacity-80">{item.detail}</p>}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

export default TaskActivityTimeline;
