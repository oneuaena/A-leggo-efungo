"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { API_BASE } from "@/lib/types";
import {
  createCustomCaseBotRoutine,
  deleteCaseBotRoutine,
  listCaseBotRoutines,
  runCaseBotRoutine,
  updateCaseBotRoutine,
  upsertCaseBotRoutine,
  type BotRoutine,
  type BotRoutineKind,
} from "@/lib/api";

type RoutineOption = {
  kind: BotRoutineKind;
  title: string;
  description: string;
};

const ROUTINE_OPTIONS: RoutineOption[] = [
  { kind: "legal_deadline_watch", title: "法定期间倒计时", description: "检查登记的答辩、上诉、执行及其他期间，提前 14 天提醒。" },
  {
    kind: "limitation_watch",
    title: "案件时效提醒",
    description: "按卷内日期粗略估算；起算点和中断情况仍需核验。",
  },
  {
    kind: "pending_actions_nudge",
    title: "待办温和提醒",
    description: "待办超过一天未处理时提醒你补件或说明暂时无法提供。",
  },
  {
    kind: "dossier_health_check",
    title: "案卷状态检查",
    description: "汇总未完成待办、未回应质疑和未解析材料数量。",
  },
];

const FREQUENCIES = [
  { value: 60, label: "每小时" },
  { value: 360, label: "每 6 小时" },
  { value: 1440, label: "每天" },
  { value: 10080, label: "每周" },
];

type Props = {
  caseId: string;
  onClose: () => void;
  onUpdated?: () => void;
};

type CustomRoutineDraft = {
  routineId: string | null;
  title: string;
  prompt: string;
  interval_minutes: number;
};

type RoutineRun = {
  execution_id: string;
  case_id: string;
  routine_id: string;
  routine_kind: string;
  routine_title: string | null;
  trigger_type: "manual" | "scheduled" | "recovery" | string;
  status: "running" | "succeeded" | "failed" | "cancelled" | "timeout" | string;
  outcome: string | null;
  started_at: string;
  finished_at: string | null;
  output_summary: string | null;
  error_summary: string | null;
};

type RoutineHistoryView = { routineId: string | null; title: string };
const ROUTINE_HISTORY_PAGE_SIZE = 20;

function displayTimestamp(value: string | null | undefined): string {
  if (!value) return "尚未运行";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "时间不可用" : date.toLocaleString("zh-CN");
}

function statusLabel(routine: BotRoutine | undefined): string {
  if (!routine?.last_status) return "尚未运行";
  if (routine.last_status === "running") return "正在执行";
  if (routine.last_status === "notified") return "已提醒";
  if (routine.last_status === "clear") return "检查完成，无需提醒";
  return "上次执行失败";
}

function runStatusLabel(run: RoutineRun): string {
  switch (run.status) {
    case "running": return "正在执行";
    case "succeeded": return run.outcome === "clear" ? "检查完成，无新事项" : "检查完成";
    case "failed": return "执行失败";
    case "cancelled": return "已取消";
    case "timeout": return "执行超时";
    default: return run.status;
  }
}

function runTriggerLabel(trigger: RoutineRun["trigger_type"]): string {
  switch (trigger) {
    case "manual": return "手动运行";
    case "scheduled": return "定时触发";
    case "recovery": return "重启恢复";
    default: return trigger;
  }
}

function runFinishedLabel(run: RoutineRun): string {
  if (run.finished_at) return displayTimestamp(run.finished_at);
  return run.status === "running" ? "进行中" : "未记录";
}

export function BotRoutineManager({ caseId, onClose, onUpdated }: Props) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [routines, setRoutines] = useState<BotRoutine[]>([]);
  const [intervals, setIntervals] = useState<Record<BotRoutineKind, number>>({
    legal_deadline_watch: 1440,
    limitation_watch: 1440,
    pending_actions_nudge: 1440,
    dossier_health_check: 1440,
  });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [customDraft, setCustomDraft] = useState<CustomRoutineDraft | null>(null);
  const [customFormError, setCustomFormError] = useState("");
  const [historyFor, setHistoryFor] = useState<RoutineHistoryView | null>(null);
  const [historyRuns, setHistoryRuns] = useState<RoutineRun[]>([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyOffset, setHistoryOffset] = useState(0);
  const [historyBusy, setHistoryBusy] = useState(false);
  const [historyError, setHistoryError] = useState("");
  const historyRequestId = useRef(0);

  const refresh = useCallback(async () => {
    const rows = await listCaseBotRoutines(caseId);
    setRoutines(rows);
    setIntervals((current) => ({
      ...current,
      ...Object.fromEntries(rows.map((row) => [row.kind, row.interval_minutes])),
    }) as Record<BotRoutineKind, number>);
  }, [caseId]);

  const loadHistory = useCallback(async (view: RoutineHistoryView, offset = 0) => {
    const requestId = ++historyRequestId.current;
    setHistoryFor(view);
    setHistoryOffset(offset);
    setHistoryBusy(true);
    setHistoryError("");
    try {
      const query = new URLSearchParams({
        limit: String(ROUTINE_HISTORY_PAGE_SIZE),
        offset: String(offset),
      });
      if (view.routineId) query.set("routine_id", view.routineId);
      const response = await fetch(
        `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/bot-routine-runs?${query.toString()}`,
      );
      if (!response.ok) {
        const raw = await response.text();
        let detail = raw || response.statusText;
        try {
          const body = JSON.parse(raw) as { detail?: string };
          if (body.detail) detail = body.detail;
        } catch {
          // Keep plain text from the server visible.
        }
        throw new Error(detail || `加载历史失败 (${response.status})`);
      }
      const data = await response.json() as { runs: RoutineRun[]; total: number; offset: number };
      if (historyRequestId.current !== requestId) return;
      setHistoryRuns(data.runs);
      setHistoryTotal(data.total);
      setHistoryOffset(data.offset);
    } catch (reason) {
      if (historyRequestId.current !== requestId) return;
      setHistoryRuns([]);
      setHistoryTotal(0);
      setHistoryError(reason instanceof Error ? reason.message : "加载运行历史失败");
    } finally {
      if (historyRequestId.current === requestId) setHistoryBusy(false);
    }
  }, [caseId]);

  useEffect(() => {
    let active = true;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    void listCaseBotRoutines(caseId)
      .then((rows) => {
        if (!active) return;
        setRoutines(rows);
        setIntervals((current) => ({
          ...current,
          ...Object.fromEntries(rows.map((row) => [row.kind, row.interval_minutes])),
        }) as Record<BotRoutineKind, number>);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "无法加载巡检任务");
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCloseRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      active = false;
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [caseId]);

  useEffect(() => {
    historyRequestId.current += 1;
    setHistoryFor(null);
    setHistoryRuns([]);
    setHistoryTotal(0);
    setHistoryOffset(0);
    setHistoryBusy(false);
    setHistoryError("");
  }, [caseId]);

  useEffect(() => {
    if (!historyFor || !historyRuns.some((run) => run.status === "running")) return;
    const timer = window.setTimeout(() => {
      void loadHistory(historyFor, historyOffset);
    }, 3000);
    return () => window.clearTimeout(timer);
  }, [historyFor, historyRuns, historyOffset, loadHistory]);

  async function perform(key: string, action: () => Promise<void>): Promise<boolean> {
    setBusy(key);
    setError("");
    setNotice("");
    try {
      await action();
      await refresh();
      onUpdated?.();
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "巡检任务更新失败");
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function setEnabled(kind: BotRoutineKind, enabled: boolean) {
    const existing = routines.find((routine) => routine.kind === kind);
    await perform(kind, async () => {
      if (enabled) {
        if (existing) await updateCaseBotRoutine(caseId, existing.id, { enabled: true });
        else await upsertCaseBotRoutine(caseId, kind, intervals[kind]);
      } else if (existing) {
        await updateCaseBotRoutine(caseId, existing.id, { enabled: false });
      }
    });
  }

  async function setFrequency(kind: BotRoutineKind, minutes: number) {
    setIntervals((current) => ({ ...current, [kind]: minutes }));
    const existing = routines.find((routine) => routine.kind === kind);
    if (!existing) return;
    await perform(kind, async () => {
      await updateCaseBotRoutine(caseId, existing.id, { interval_minutes: minutes });
    });
  }

  async function runNow(routine: BotRoutine) {
    await perform(routine.kind === "custom" ? routine.id : routine.kind, async () => {
      const result = await runCaseBotRoutine(caseId, routine.id);
      setNotice(
        result.running || result.routine.last_status === "running"
          ? "这项工作流正在执行，请稍后查看结果。"
          : result.discarded
          ? "执行期间工作流已变更，本次结果已丢弃。"
          : result.routine.last_status === "error"
            ? "本次巡检失败，请打开运行历史查看错误原因。"
          : result.routine.last_status === "clear"
            ? "巡检完成，当前没有新事项。"
            : result.notified
              ? "巡检完成，已发送提醒。"
              : "巡检完成，未产生新提醒。",
      );
    });
  }

  async function remove(routine: BotRoutine) {
    await perform(routine.kind === "custom" ? routine.id : routine.kind, async () => {
      await deleteCaseBotRoutine(caseId, routine.id);
    });
  }

  function beginCustomCreate() {
    setCustomFormError("");
    setCustomDraft({ routineId: null, title: "", prompt: "", interval_minutes: 1440 });
  }

  function beginCustomEdit(routine: BotRoutine) {
    setCustomFormError("");
    setCustomDraft({
      routineId: routine.id,
      title: routine.title || "",
      prompt: routine.prompt || "",
      interval_minutes: routine.interval_minutes,
    });
  }

  async function saveCustom(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!customDraft) return;
    const title = customDraft.title.trim();
    const prompt = customDraft.prompt.trim();
    if (!title || title.length > 100) {
      setCustomFormError("标题需为 1–100 个字符。");
      return;
    }
    if (!prompt || prompt.length > 4000) {
      setCustomFormError("提示词需为 1–4000 个字符。");
      return;
    }
    if (!Number.isInteger(customDraft.interval_minutes) || customDraft.interval_minutes < 60 || customDraft.interval_minutes > 525600) {
      setCustomFormError("频率需为 60–525600 分钟。");
      return;
    }
    setCustomFormError("");
    const editing = Boolean(customDraft.routineId);
    const saved = await perform(customDraft.routineId || "custom-create", async () => {
      if (customDraft.routineId) {
        await updateCaseBotRoutine(caseId, customDraft.routineId, {
          title,
          prompt,
          interval_minutes: customDraft.interval_minutes,
        });
      } else {
        await createCustomCaseBotRoutine(caseId, {
          title,
          prompt,
          interval_minutes: customDraft.interval_minutes,
        });
      }
    });
    if (saved) {
      setCustomDraft(null);
      setNotice(editing ? "自定义工作流已保存。" : "自定义工作流已创建并启用。首次运行时间按所选频率安排。");
    }
  }

  async function setCustomEnabled(routine: BotRoutine, enabled: boolean) {
    await perform(routine.id, async () => {
      await updateCaseBotRoutine(caseId, routine.id, { enabled });
    });
  }

  return (
    <div className="fixed inset-0 z-50 overflow-y-auto bg-slate-900/40 p-2 pb-[max(env(safe-area-inset-bottom),0.5rem)] pt-[max(env(safe-area-inset-top),0.5rem)] sm:flex sm:items-center sm:justify-center sm:p-4" role="presentation">
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="bot-routine-title"
        className="mx-auto my-2 flex max-h-[calc(100vh-1rem)] w-full max-w-2xl flex-col overflow-hidden rounded-2xl bg-white shadow-2xl sm:my-0 sm:max-h-[90vh]"
      >
        <header className="flex shrink-0 items-start justify-between gap-3 border-b border-slate-100 px-4 py-4 sm:px-5">
          <div className="min-w-0">
            <h2 id="bot-routine-title" className="text-base font-semibold text-slate-900">定时巡检</h2>
            <p className="mt-1 text-xs leading-5 text-slate-500">
              固定巡检按案卷状态生成提醒；自定义工作流仅做只读检查，不代替律师判断。本机应用关闭时会暂停，重新启动后继续。
            </p>
            <button
              type="button"
              onClick={() => void loadHistory({ routineId: null, title: "全部巡检运行历史" }, 0)}
              className="mt-2 min-h-10 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              查看全部运行历史
            </button>
          </div>
          <button
            type="button"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-slate-500 hover:bg-slate-100 focus:outline-none focus:ring-2 focus:ring-slate-400"
            onClick={onClose}
            aria-label="关闭定时巡检"
          >
            <span aria-hidden="true">✕</span>
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-3 sm:px-5 sm:py-4">
          {error && <p className="mb-3 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800" role="alert">{error}</p>}
          {notice && <p className="mb-3 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800" role="status">{notice}</p>}
          {historyFor && (
            <section className="mb-4 rounded-xl border border-[#d8e2ee] bg-[#f7f9fc] p-3 sm:p-4" aria-label={historyFor.title}>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h3 className="text-sm font-semibold text-slate-900">{historyFor.title}</h3>
                  <p className="mt-1 text-[11px] text-slate-500">按真实执行记录保存；重启未完成的运行会标为超时后再进入恢复检查。</p>
                </div>
                <button
                  type="button"
                  onClick={() => setHistoryFor(null)}
                  className="min-h-10 shrink-0 rounded-lg px-3 text-xs font-medium text-slate-600 hover:bg-white"
                >
                  收起
                </button>
              </div>
              {historyError && <p className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800" role="alert">{historyError}</p>}
              {historyBusy ? (
                <p className="py-6 text-center text-xs text-slate-500" role="status">正在加载运行历史…</p>
              ) : historyRuns.length === 0 ? (
                <p className="mt-3 rounded-lg border border-dashed border-slate-300 bg-white px-3 py-5 text-center text-xs text-slate-500">
                  {historyError ? "历史暂时无法读取。" : "还没有该范围内的运行记录。"}
                </p>
              ) : (
                <ol className="mt-3 space-y-2">
                  {historyRuns.map((run) => (
                    <li key={run.execution_id} className="rounded-lg border border-slate-200 bg-white p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p className="min-w-0 text-xs font-semibold text-slate-800">
                          {run.routine_title || run.routine_kind}
                          <span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
                            {runStatusLabel(run)}
                          </span>
                        </p>
                        <span className="text-[10px] text-slate-500">{runTriggerLabel(run.trigger_type)}</span>
                      </div>
                      <dl className="mt-2 grid grid-cols-1 gap-x-3 gap-y-1 text-[10px] leading-4 text-slate-500 sm:grid-cols-2">
                        <div><dt className="inline font-medium text-slate-600">开始：</dt><dd className="inline">{displayTimestamp(run.started_at)}</dd></div>
                        <div><dt className="inline font-medium text-slate-600">结束：</dt><dd className="inline">{runFinishedLabel(run)}</dd></div>
                        <div className="sm:col-span-2 break-all"><dt className="inline font-medium text-slate-600">执行编号：</dt><dd className="inline">{run.execution_id}</dd></div>
                      </dl>
                      {run.output_summary && (
                        <div className="mt-2 rounded-lg bg-slate-50 p-2.5">
                          <p className="text-[10px] font-semibold text-slate-600">本次结果</p>
                          <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-slate-700">{run.output_summary}</p>
                        </div>
                      )}
                      {run.error_summary && (
                        <div className="mt-2 rounded-lg bg-rose-50 p-2.5">
                          <p className="text-[10px] font-semibold text-rose-700">错误或取消原因</p>
                          <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-rose-800">{run.error_summary}</p>
                        </div>
                      )}
                    </li>
                  ))}
                </ol>
              )}
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-3">
                <p className="text-[10px] text-slate-500">
                  {historyTotal ? `${historyOffset + 1}–${historyOffset + historyRuns.length} / ${historyTotal} 条` : "0 条"}
                </p>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={historyBusy || historyOffset <= 0}
                    onClick={() => void loadHistory(historyFor, Math.max(0, historyOffset - ROUTINE_HISTORY_PAGE_SIZE))}
                    className="min-h-10 rounded-lg border border-slate-300 px-3 text-xs font-medium text-slate-700 disabled:opacity-40"
                  >
                    上一页
                  </button>
                  <button
                    type="button"
                    disabled={historyBusy || historyOffset + ROUTINE_HISTORY_PAGE_SIZE >= historyTotal}
                    onClick={() => void loadHistory(historyFor, historyOffset + ROUTINE_HISTORY_PAGE_SIZE)}
                    className="min-h-10 rounded-lg border border-slate-300 px-3 text-xs font-medium text-slate-700 disabled:opacity-40"
                  >
                    下一页
                  </button>
                </div>
              </div>
            </section>
          )}
          {loading ? (
            <p className="py-8 text-center text-sm text-slate-500" role="status">正在加载巡检任务…</p>
          ) : (
            <div className="space-y-3">
              {ROUTINE_OPTIONS.map((option) => {
                const routine = routines.find((item) => item.kind === option.kind);
                const enabled = !!routine?.enabled;
                const interval = routine?.interval_minutes ?? intervals[option.kind];
                const rowBusy = busy === option.kind;
                return (
                  <article key={option.kind} className="rounded-xl border border-slate-200 p-3 sm:p-4">
                    <div className="flex items-start gap-3">
                      <input
                        id={`bot-routine-${option.kind}`}
                        type="checkbox"
                        checked={enabled}
                        disabled={loading || rowBusy}
                        onChange={(event) => void setEnabled(option.kind, event.target.checked)}
                        className="mt-1 h-5 w-5 shrink-0 rounded border-slate-300 accent-[#172b48]"
                      />
                      <div className="min-w-0 flex-1">
                        <label htmlFor={`bot-routine-${option.kind}`} className="block cursor-pointer text-sm font-medium text-slate-900">
                          {option.title}
                        </label>
                        <p className="mt-1 text-xs leading-5 text-slate-500">{option.description}</p>
                      </div>
                    </div>

                    <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
                      <label className="block min-w-0 text-xs text-slate-600">
                        <span className="mb-1 block">巡检频率</span>
                        <select
                          aria-label={`${option.title}巡检频率`}
                          value={interval}
                          disabled={rowBusy}
                          onChange={(event) => void setFrequency(option.kind, Number(event.target.value))}
                          className="min-h-11 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/50"
                        >
                          {!FREQUENCIES.some((frequency) => frequency.value === interval) && (
                            <option value={interval}>每 {interval} 分钟（自定义）</option>
                          )}
                          {FREQUENCIES.map((frequency) => (
                            <option key={frequency.value} value={frequency.value}>{frequency.label}</option>
                          ))}
                        </select>
                      </label>
                      <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
                        <button
                          type="button"
                          disabled={!routine?.enabled || rowBusy}
                          onClick={() => routine && void runNow(routine)}
                          className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          {rowBusy ? "处理中…" : "立即检查"}
                        </button>
                        {routine && (
                          <button
                            type="button"
                            disabled={rowBusy}
                            onClick={() => void loadHistory({ routineId: routine.id, title: `${option.title}运行历史` }, 0)}
                            className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                          >
                            运行历史
                          </button>
                        )}
                        {routine && (
                          <button
                            type="button"
                            disabled={rowBusy}
                            onClick={() => void remove(routine)}
                            className="min-h-11 rounded-lg border border-rose-200 px-3 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-40"
                          >
                            删除
                          </button>
                        )}
                      </div>
                    </div>

                    <dl className="mt-3 grid grid-cols-1 gap-1 border-t border-slate-100 pt-3 text-[11px] leading-5 text-slate-500 sm:grid-cols-2">
                      <div>
                        <dt className="inline font-medium text-slate-600">状态：</dt>
                        <dd className="inline">{enabled ? statusLabel(routine) : routine ? "已暂停" : "未启用"}</dd>
                      </div>
                      <div>
                        <dt className="inline font-medium text-slate-600">上次运行：</dt>
                        <dd className="inline">{displayTimestamp(routine?.last_run_at)}</dd>
                      </div>
                      {routine?.enabled && (
                        <div className="sm:col-span-2">
                          <dt className="inline font-medium text-slate-600">下次检查：</dt>
                          <dd className="inline">{displayTimestamp(routine.next_run_at)}</dd>
                        </div>
                      )}
                      {routine?.last_status === "error" && routine.last_error && (
                        <div className="sm:col-span-2 text-rose-700">
                          <dt className="inline font-medium">最近错误：</dt>
                          <dd className="inline">{routine.last_error}</dd>
                        </div>
                      )}
                    </dl>
                  </article>
                );
              })}

              <section className="rounded-xl border border-[#d8e2ee] bg-[#f7f9fc] p-3 sm:p-4" aria-labelledby="custom-routines-heading">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h3 id="custom-routines-heading" className="text-sm font-semibold text-slate-900">自定义案卷工作流</h3>
                    <p className="mt-1 text-xs leading-5 text-slate-500">只读检查案卷与匹配的材料片段；不会修改案卷或联系外部人员。</p>
                  </div>
                  <button
                    type="button"
                    disabled={routines.filter((routine) => routine.kind === "custom").length >= 20 || busy === "custom-create"}
                    onClick={beginCustomCreate}
                    className="min-h-11 rounded-lg bg-[#172b48] px-4 text-xs font-semibold text-white hover:bg-[#243f62] disabled:opacity-40"
                  >
                    新建工作流
                  </button>
                </div>

                {routines.filter((routine) => routine.kind === "custom").length === 0 ? (
                  <p className="mt-3 rounded-lg border border-dashed border-slate-300 bg-white px-3 py-4 text-center text-xs text-slate-500">还没有自定义工作流。</p>
                ) : (
                  <div className="mt-3 space-y-3">
                    {routines.filter((routine) => routine.kind === "custom").map((routine) => {
                      const rowBusy = busy === routine.id;
                      return (
                        <article key={routine.id} className="rounded-xl border border-slate-200 bg-white p-3 sm:p-4">
                          <div className="flex items-start gap-3">
                            <input
                              id={`custom-routine-${routine.id}`}
                              type="checkbox"
                              checked={routine.enabled}
                              disabled={rowBusy}
                              onChange={(event) => void setCustomEnabled(routine, event.target.checked)}
                              className="mt-1 h-5 w-5 shrink-0 rounded border-slate-300 accent-[#172b48]"
                            />
                            <div className="min-w-0 flex-1">
                              <label htmlFor={`custom-routine-${routine.id}`} className="block cursor-pointer break-words text-sm font-medium text-slate-900">
                                {routine.title || "未命名工作流"}
                              </label>
                              <p className="mt-1 line-clamp-3 whitespace-pre-wrap break-words text-xs leading-5 text-slate-500">{routine.prompt}</p>
                            </div>
                          </div>
                          <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center">
                            <p className="text-xs text-slate-600">每 {routine.interval_minutes} 分钟检查一次</p>
                            <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
                              <button type="button" disabled={rowBusy} onClick={() => beginCustomEdit(routine)} className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-40">编辑</button>
                              <button type="button" disabled={!routine.enabled || rowBusy} onClick={() => void runNow(routine)} className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-40">{rowBusy ? "处理中…" : "立即运行"}</button>
                              <button type="button" disabled={rowBusy} onClick={() => void loadHistory({ routineId: routine.id, title: `${routine.title || "自定义工作流"}运行历史` }, 0)} className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-40">运行历史</button>
                              <button type="button" disabled={rowBusy} onClick={() => void remove(routine)} className="min-h-11 rounded-lg border border-rose-200 px-3 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-40">删除</button>
                            </div>
                          </div>
                          <dl className="mt-3 grid grid-cols-1 gap-1 border-t border-slate-100 pt-3 text-[11px] leading-5 text-slate-500 sm:grid-cols-2">
                            <div><dt className="inline font-medium text-slate-600">状态：</dt><dd className="inline">{routine.enabled ? statusLabel(routine) : "已暂停"}</dd></div>
                            <div><dt className="inline font-medium text-slate-600">上次运行：</dt><dd className="inline">{displayTimestamp(routine.last_run_at)}</dd></div>
                            {routine.enabled && <div className="sm:col-span-2"><dt className="inline font-medium text-slate-600">下次检查：</dt><dd className="inline">{displayTimestamp(routine.next_run_at)}</dd></div>}
                            {routine.last_status === "error" && routine.last_error && <div className="sm:col-span-2 text-rose-700"><dt className="inline font-medium">最近错误：</dt><dd className="inline">{routine.last_error}</dd></div>}
                          </dl>
                          {routine.last_output && routine.last_output !== "NO_UPDATE" && (
                            <div className="mt-3 rounded-lg bg-slate-50 p-3">
                              <p className="text-[11px] font-semibold text-slate-600">最近一次结果</p>
                              <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-slate-700">{routine.last_output}</p>
                            </div>
                          )}
                          {routine.last_output === "NO_UPDATE" && <p className="mt-3 text-[11px] text-slate-500">最近一次结果：当前没有新事项。</p>}
                        </article>
                      );
                    })}
                  </div>
                )}
              </section>

              {customDraft && (
                <form onSubmit={(event) => void saveCustom(event)} className="rounded-xl border border-slate-300 bg-white p-3 sm:p-4">
                  <h3 className="text-sm font-semibold text-slate-900">{customDraft.routineId ? "编辑自定义工作流" : "新建自定义工作流"}</h3>
                  <p className="mt-1 text-xs leading-5 text-slate-500">提示词仅用于确定只读检查主题，不能改变系统安全限制。</p>
                  {customFormError && <p className="mt-3 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-800" role="alert">{customFormError}</p>}
                  <label className="mt-3 block text-xs font-medium text-slate-700">
                    标题 <span className="font-normal text-slate-400">{customDraft.title.length}/100</span>
                    <input
                      autoComplete="off"
                      maxLength={100}
                      required
                      value={customDraft.title}
                      onChange={(event) => setCustomDraft({ ...customDraft, title: event.target.value })}
                      className="mt-1 min-h-11 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-normal text-slate-900 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/50"
                      placeholder="例如：检查工资支付记录的新变化"
                    />
                  </label>
                  <label className="mt-3 block text-xs font-medium text-slate-700">
                    检查提示词 <span className="font-normal text-slate-400">{customDraft.prompt.length}/4000</span>
                    <textarea
                      maxLength={4000}
                      required
                      rows={5}
                      value={customDraft.prompt}
                      onChange={(event) => setCustomDraft({ ...customDraft, prompt: event.target.value })}
                      className="mt-1 w-full resize-y rounded-lg border border-slate-300 px-3 py-2 text-sm font-normal leading-5 text-slate-900 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/50"
                      placeholder="说明要关注哪些案卷变化、材料关键词或状态。"
                    />
                  </label>
                  <label className="mt-3 block text-xs font-medium text-slate-700">
                    检查间隔（分钟，60–525600）
                    <input
                      type="number"
                      min={60}
                      max={525600}
                      step={1}
                      required
                      value={customDraft.interval_minutes}
                      onChange={(event) => setCustomDraft({ ...customDraft, interval_minutes: Number(event.target.value) })}
                      className="mt-1 min-h-11 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-normal text-slate-900 focus:outline-none focus:ring-2 focus:ring-[#7894b7]/50"
                    />
                  </label>
                  <div className="mt-4 grid grid-cols-2 gap-2">
                    <button type="button" disabled={busy === (customDraft.routineId || "custom-create")} onClick={() => setCustomDraft(null)} className="min-h-11 rounded-lg border border-slate-300 px-4 text-sm font-semibold text-slate-700 hover:bg-slate-50">取消</button>
                    <button type="submit" disabled={busy === (customDraft.routineId || "custom-create")} className="min-h-11 rounded-lg bg-[#172b48] px-4 text-sm font-semibold text-white hover:bg-[#243f62] disabled:opacity-40">{busy === (customDraft.routineId || "custom-create") ? "正在保存…" : "保存工作流"}</button>
                  </div>
                </form>
              )}
            </div>
          )}
        </div>

        <footer className="flex shrink-0 justify-end border-t border-slate-100 px-4 py-3 sm:px-5">
          <button type="button" onClick={onClose} className="min-h-11 rounded-lg bg-[#172b48] px-5 text-sm font-semibold text-white hover:bg-[#243f62]">
            完成
          </button>
        </footer>
      </section>
    </div>
  );
}
