"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createCase,
  bootstrapChat,
  createBotFromTemplate,
  deleteCaseBotRoutine,
  fetchCaseAnalytics,
  fetchMockHearing,
  getAudit,
  getCase,
  getDeliverables,
  getHealth,
  getMessages,
  getWarRoom,
  listCases,
  listBotSkills,
  listBotTemplates,
  listCaseBotRoutines,
  listDemoScenarios,
  listRules,
  loadDemo,
  markRead,
  postMessage,
  streamChatMessage,
  retireBot,
  stopRun,
  submitAction,
  submitSupplement,
  uploadEvidence,
  uploadEvidenceBatch,
  updateCaseBotRoutine,
  upsertCaseBotRoutine,
  type BotRoutine,
  type BotRoutineKind,
  type BotSkillOption,
  type BotTemplateOption,
} from "@/lib/api";
import { subscribeCase } from "@/lib/sse";
import {
  BARS,
  CASE_TYPE_LABEL,
  RUNTIME_LABEL,
  STAGES,
  STATUS_LABEL,
  type AuditEntry,
  type CaseAnalytics,
  type CaseDetail,
  type CaseSearchHit,
  type CaseSummary,
  type CaseType,
  type ChatMessage,
  type DeliverablesResponse,
  type DemoScenario,
  type HearingDrill,
  type StrategyRule,
} from "@/lib/types";
import { DossierView } from "./DossierView";
import { MockHearingPanel } from "./MockHearingPanel";
import { SearchPanel } from "./SearchPanel";
import { StrategyAuditPanel } from "./StrategyAuditPanel";
import { GrokBotView } from "./GrokBotView";

type Tab = "chat" | "war" | "dossier" | "search" | "hearing" | "audit";

const ROUTINE_OPTIONS: { kind: BotRoutineKind; title: string; description: string }[] = [
  {
    kind: "limitation_watch",
    title: "仲裁时效提醒",
    description: "按卷内日期做参考估算，提醒临近日期并说明需要进一步核验。",
  },
  {
    kind: "pending_actions_nudge",
    title: "待办温和提醒",
    description: "待办超过一天未处理时提醒你补件或说明暂时无法提供。",
  },
  {
    kind: "dossier_health_check",
    title: "案卷状态检查",
    description: "定期汇总未完成待办、未回应质疑和未解析材料数量。",
  },
];

export function Workspace() {
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [scenarios, setScenarios] = useState<DemoScenario[]>([]);
  const [selectedScenario, setSelectedScenario] = useState("wage_arrears");
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [analytics, setAnalytics] = useState<CaseAnalytics | null>(null);
  const [deliverables, setDeliverables] = useState<DeliverablesResponse | null>(null);
  const [drills, setDrills] = useState<HearingDrill[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [war, setWar] = useState<ChatMessage[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [rules, setRules] = useState<StrategyRule[]>([]);

  const [tab, setTab] = useState<Tab>("chat");
  const [grokMode, setGrokMode] = useState(true);
  const [agent, setAgent] = useState("efango");
  const [draft, setDraft] = useState("");
  const [chatPending, setChatPending] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [streamingAgentName, setStreamingAgentName] = useState("Efango");
  const [chatError, setChatError] = useState<string | null>(null);
  const [fileUploadStatus, setFileUploadStatus] = useState("");
  const [botSkills, setBotSkills] = useState<BotSkillOption[]>([]);
  const [botTemplates, setBotTemplates] = useState<BotTemplateOption[]>([]);
  const [botRoutines, setBotRoutines] = useState<BotRoutine[]>([]);
  const [routineManagerOpen, setRoutineManagerOpen] = useState(false);
  const [routineIntervals, setRoutineIntervals] = useState<Record<BotRoutineKind, number>>({
    limitation_watch: 1440,
    pending_actions_nudge: 1440,
    dossier_health_check: 1440,
  });
  const [title, setTitle] = useState("");
  const [newCaseType, setNewCaseType] = useState<CaseType>("wage_arrears");
  const [health, setHealth] = useState<"unknown" | "down" | "ready" | "nokey">("unknown");
  const [error, setError] = useState("");
  const [attention, setAttention] = useState<string | null>(null);
  const [focusMessage, setFocusMessage] = useState<string | null>(null);
  const [focusEvidenceId, setFocusEvidenceId] = useState<string | null>(null);
  const [onlyDisagreements, setOnlyDisagreements] = useState(false);
  const [busy, setBusy] = useState(false);

  const refreshLists = useCallback(async () => {
    const [nextCases, nextRules] = await Promise.all([listCases(), listRules()]);
    setCases(nextCases);
    setRules(nextRules);
  }, []);

  const refreshCase = useCallback(async (caseId: string) => {
    const [nextDetail, nextMessages, nextWar, nextAudit, nextAnalytics, nextDrills] = await Promise.all([
      getCase(caseId),
      getMessages(caseId),
      getWarRoom(caseId),
      getAudit(caseId),
      fetchCaseAnalytics(caseId),
      fetchMockHearing(caseId),
    ]);
    setDetail(nextDetail);
    setMessages(nextMessages);
    setWar(nextWar);
    setAudit(nextAudit);
    setAnalytics(nextAnalytics);
    setDrills(nextDrills);
    if (nextDetail.deliverables_ready) {
      const docs = await getDeliverables(caseId);
      setDeliverables(docs);
    } else {
      setDeliverables(null);
    }
    return nextDetail;
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        const [status, scList, skills, templates] = await Promise.all([
          getHealth(),
          listDemoScenarios().catch(() => [] as DemoScenario[]),
          listBotSkills().catch(() => [] as BotSkillOption[]),
          listBotTemplates().catch(() => [] as BotTemplateOption[]),
        ]);
        setHealth(status.llm_configured ? "ready" : "nokey");
        if (scList.length) setScenarios(scList);
        setBotSkills(skills);
        setBotTemplates(templates);
        await refreshLists();
      } catch {
        setHealth("down");
      }
    })();
  }, [refreshLists]);

  useEffect(() => {
    if (!selected) {
      setBotRoutines([]);
      return;
    }
    void listCaseBotRoutines(selected)
      .then(setBotRoutines)
      .catch(() => setBotRoutines([]));
  }, [selected]);

  useEffect(() => {
    if (!selected) return;
    let stop = () => {};
    void refreshCase(selected)
      .then(() => refreshLists())
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "加载失败"));
    stop = subscribeCase(
      selected,
      () => {
        void refreshCase(selected).then((next) => {
          if (tab !== "chat" && next.unread_count > 0) {
            setAttention("Efango 有新消息找你");
          }
        });
        void refreshLists();
      },
      async () => {
        setDetail((current) => (current ? { ...current, progress: {} } : current));
        await refreshCase(selected);
        await refreshLists();
      },
    );
    return () => stop();
  }, [selected, refreshCase, refreshLists, tab]);

  useEffect(() => {
    if (tab === "chat" && selected && (detail?.unread_count ?? 0) > 0) {
      void markRead(selected).then(() => refreshLists());
      setAttention(null);
    }
  }, [tab, selected, detail?.unread_count, refreshLists]);

  const visibleMessages = useMemo(() => {
    if (agent === "efango") return messages;
    const specialist = war.filter((item) => item.sender === agent);
    const direct = messages.filter((item) => item.sender === agent || item.sender === "user");
    return [...specialist, ...direct].sort((a, b) => a.created_at.localeCompare(b.created_at));
  }, [agent, messages, war]);

  const displayedWar = useMemo(
    () => (onlyDisagreements ? war.filter((m) => m.disagreement) : war),
    [onlyDisagreements, war],
  );

  async function guard(work: () => Promise<void>) {
    setError("");
    setBusy(true);
    try {
      await work();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }

  function handleSearchJump(hit: CaseSearchHit) {
    if (hit.type === "evidence") {
      setFocusEvidenceId(hit.id);
      setTab("dossier");
    } else if (hit.type === "fact" || hit.type === "citation") {
      setTab("dossier");
    } else if (hit.type === "war_room") {
      setTab("war");
    } else {
      setFocusMessage(hit.id);
      setTab("chat");
    }
  }

  async function handleBotSubmit() {
    const raw = draft.trim();
    if (!raw || chatPending) return;
    const skillMatch = raw.match(/^\/([a-z0-9][a-z0-9_-]{1,39})(?:\s+|$)/i);
    const skillSlug = skillMatch?.[1];
    const skill = skillSlug ? botSkills.find((item) => item.slug === skillSlug) : undefined;
    const question = skillMatch ? raw.slice(skillMatch[0].length).trim() : raw;
    const messageBody = question || (skill ? `请执行“${skill.title}”技能。` : raw);
    setDraft("");
    setChatError(null);
    setStreamingText("");
    setChatPending(true);
    let activeCaseId = selected;
    let userMessageSaved = false;
    const handlers = {
      onMeta: (meta: { case_id: string; user_message_id: string; agent_slug: string; agent_name: string }) => {
        activeCaseId = meta.case_id;
        userMessageSaved = true;
        setAgent(meta.agent_slug);
        setStreamingAgentName(meta.agent_name);
        if (!selected) {
          setSelected(meta.case_id);
          void refreshLists();
        }
      },
      onDelta: (piece: string) => setStreamingText((current) => current + piece),
    };
    try {
      if (selected) await streamChatMessage(selected, messageBody, skillSlug, handlers);
      else await bootstrapChat(messageBody, skillSlug, handlers);
      if (activeCaseId) {
        await refreshCase(activeCaseId);
        await refreshLists();
      }
    } catch (reason) {
      setChatError(reason instanceof Error ? reason.message : "消息发送失败");
      if (!userMessageSaved) setDraft(raw);
    } finally {
      setChatPending(false);
      setStreamingText("");
    }
  }

  async function handleBotFileUpload(files: File[]) {
    if (!selected || files.length === 0) {
      setChatError("先发送第一句话创建案卷，再上传材料。");
      return;
    }
    setChatError(null);
    setFileUploadStatus(`正在上传 ${files.length} 份材料…`);
    try {
      const result = await uploadEvidenceBatch(selected, files);
      setFileUploadStatus(`已上传 ${result.uploaded_count} 份，可检索 ${result.parsed_count} 份`);
      await refreshCase(selected);
      await refreshLists();
    } catch (reason) {
      setChatError(reason instanceof Error ? reason.message : "文件上传失败");
      setFileUploadStatus("");
    }
  }

  async function refreshBotRoutines() {
    if (!selected) return;
    setBotRoutines(await listCaseBotRoutines(selected));
  }

  async function toggleRoutine(kind: BotRoutineKind, enabled: boolean) {
    if (!selected) return;
    const existing = botRoutines.find((routine) => routine.kind === kind);
    if (enabled) {
      if (existing) await updateCaseBotRoutine(selected, existing.id, { enabled: true });
      else await upsertCaseBotRoutine(selected, kind, routineIntervals[kind]);
    } else if (existing) {
      await updateCaseBotRoutine(selected, existing.id, { enabled: false });
    }
    await refreshBotRoutines();
  }

  async function setRoutineInterval(kind: BotRoutineKind, minutes: number) {
    setRoutineIntervals((current) => ({ ...current, [kind]: minutes }));
    if (!selected) return;
    const existing = botRoutines.find((routine) => routine.kind === kind);
    if (existing) {
      await updateCaseBotRoutine(selected, existing.id, { interval_minutes: minutes });
      await refreshBotRoutines();
    }
  }

  async function handleCreateBot(slug: string) {
    if (!selected) {
      setChatError("先发送第一句话创建案卷，再添加协作 Bot。");
      return;
    }
    await guard(async () => {
      await createBotFromTemplate(selected, slug);
      await refreshCase(selected);
      await refreshLists();
    });
  }

  const enabledRoutineCount = botRoutines.filter((routine) => routine.enabled).length;
  const routineSummary = enabledRoutineCount
    ? `${enabledRoutineCount} 项巡检已启用`
    : "尚未启用巡检任务";

  if (grokMode) {
    return (
      <div className="relative h-screen min-h-0 bg-[#fafbfc]">
        <GrokBotView
          caseTitle={detail?.title}
          messages={messages}
          draft={draft}
          setDraft={setDraft}
          onSubmit={() => void handleBotSubmit()}
          pending={chatPending}
          streamingText={streamingText}
          streamingAgentName={streamingAgentName}
          error={chatError}
          agents={(detail?.agents || [])
            .filter((item) => item.status === "active")
            .map((item) => ({ slug: item.slug, displayName: item.display_name, role: item.role }))}
          skills={botSkills.map((skill) => ({ slug: skill.slug, name: skill.title, description: skill.description }))}
          templates={botTemplates}
          hasCase={!!selected}
          modelReady={health === "ready"}
          onFiles={handleBotFileUpload}
          fileUploadStatus={fileUploadStatus}
          routineSummary={routineSummary}
          onCreateBot={handleCreateBot}
          onManageRoutines={() => {
            if (!selected) {
              setChatError("先发送第一句话创建案卷，再设置定时巡检。");
              return;
            }
            setRoutineManagerOpen(true);
          }}
          onOpenWorkbench={() => setGrokMode(false)}
        />
        {routineManagerOpen && selected && (
          <div className="fixed inset-0 z-30 flex items-center justify-center bg-slate-900/40 p-4" role="presentation">
            <section
              role="dialog"
              aria-modal="true"
              aria-labelledby="routine-manager-title"
              className="max-h-[90vh] w-full max-w-2xl overflow-auto rounded-2xl bg-white p-5 shadow-2xl"
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 id="routine-manager-title" className="text-base font-semibold text-slate-900">定时巡检</h2>
                  <p className="mt-1 text-xs leading-5 text-slate-500">巡检基于案卷状态做提醒，不会替代律师判断。本机应用关闭时巡检会暂停，重新启动后继续。</p>
                </div>
                <button type="button" className="rounded-lg px-2 py-1 text-sm text-slate-500 hover:bg-slate-100" onClick={() => setRoutineManagerOpen(false)} aria-label="关闭">✕</button>
              </div>
              <div className="mt-4 space-y-3">
                {ROUTINE_OPTIONS.map((option) => {
                  const routine = botRoutines.find((item) => item.kind === option.kind);
                  const enabled = !!routine?.enabled;
                  const interval = routine?.interval_minutes ?? routineIntervals[option.kind];
                  return (
                    <div key={option.kind} className="rounded-xl border border-slate-200 p-4">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <input
                              id={`routine-${option.kind}`}
                              type="checkbox"
                              checked={enabled}
                              onChange={(event) => void guard(async () => toggleRoutine(option.kind, event.target.checked))}
                              className="h-4 w-4 rounded border-slate-300"
                            />
                            <label htmlFor={`routine-${option.kind}`} className="text-sm font-medium text-slate-800">{option.title}</label>
                          </div>
                          <p className="mt-1 pl-6 text-xs leading-5 text-slate-500">{option.description}</p>
                          {routine?.next_run_at && enabled && (
                            <p className="mt-1 pl-6 text-[10px] text-slate-400">下次巡检：{new Date(routine.next_run_at).toLocaleString("zh-CN")}</p>
                          )}
                        </div>
                        <div className="flex items-center gap-2">
                          <select
                            aria-label={`${option.title}频率`}
                            value={interval}
                            onChange={(event) => void guard(async () => setRoutineInterval(option.kind, Number(event.target.value)))}
                            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700"
                          >
                            <option value={60}>每小时</option>
                            <option value={360}>每 6 小时</option>
                            <option value={1440}>每天</option>
                            <option value={10080}>每周</option>
                          </select>
                          {routine && (
                            <button
                              type="button"
                              className="rounded-lg px-2 py-1.5 text-[11px] text-slate-500 hover:bg-rose-50 hover:text-rose-700"
                              aria-label={`删除${option.title}`}
                              onClick={() => void guard(async () => {
                                await deleteCaseBotRoutine(selected, routine.id);
                                await refreshBotRoutines();
                              })}
                            >
                              删除
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div className="mt-5 flex justify-end gap-2">
                <button type="button" className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50" onClick={() => setRoutineManagerOpen(false)}>取消</button>
                <button type="button" className="rounded-lg bg-[#172b48] px-3 py-2 text-xs font-semibold text-white hover:bg-[#243f62]" onClick={() => setRoutineManagerOpen(false)}>完成</button>
              </div>
            </section>
          </div>
        )}
        {error && (
          <div className="fixed bottom-4 left-4 right-4 z-40 mx-auto flex max-w-xl items-center justify-between rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800 shadow-lg">
            <span>{error}</span>
            <button type="button" className="ml-3 underline" onClick={() => setError("")}>关闭</button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex h-screen flex-col bg-[#f6f7f9]">
      <header className="flex flex-wrap items-center gap-3 border-b border-line bg-white px-4 py-2.5 shadow-sm">
        <div className="pr-2">
          <div className="brand-mark text-sm font-bold text-navy">A-LEGGO EFANGO · 数字律所实务台</div>
          <div className="text-[11px] text-slate-500">Justice belongs to everyone. 正义属于每一个人。</div>
        </div>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold text-slate-900">
            {detail?.title || "尚未选择案件（支持新建真实案件或一键加载多场景演示）"}
          </div>
          {detail && (
            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="rounded-full border border-[#1f3a5f]/20 bg-slate-100 px-2 py-0.5 font-medium text-[#1f3a5f]">
                {CASE_TYPE_LABEL[detail.case_type] || detail.case_type}
              </span>
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-700">
                {STATUS_LABEL[detail.status] || detail.status}
              </span>
              {detail.deliverables_ready && (
                <span className="rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 font-medium text-emerald-800">
                  终稿可导出
                </span>
              )}
              {detail.halted && (
                <span className="rounded-full bg-amber-50 px-2 py-0.5 text-amber-800">已停止</span>
              )}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            className="rounded border border-line bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            onClick={() => setGrokMode(true)}
            type="button"
          >
            简洁聊天
          </button>
          <select
            className="rounded border border-line bg-white px-2.5 py-1.5 text-xs text-slate-700"
            value={selectedScenario}
            onChange={(e) => setSelectedScenario(e.target.value)}
            aria-label="选择演示场景"
          >
            {scenarios.length > 0 ? (
              scenarios.map((sc) => (
                <option key={sc.key} value={sc.key}>
                  {sc.label}
                </option>
              ))
            ) : (
              <>
                <option value="wage_arrears">拖欠劳动报酬（欠薪）</option>
                <option value="illegal_dismissal">违法解除赔偿金 (2N)</option>
                <option value="overtime_no_contract">加班及未签合同二倍工资</option>
              </>
            )}
          </select>
          <button
            className="rounded bg-navy px-3 py-1.5 text-xs font-medium text-white hover:bg-[#162b47] disabled:opacity-50"
            disabled={busy}
            onClick={() =>
              void guard(async () => {
                const created = await loadDemo(selectedScenario);
                setSelected(created.id);
                setAgent("efango");
                setTab("chat");
                await refreshLists();
              })
            }
          >
            加载演示案卷
          </button>
          <button
            className="rounded border border-line px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            disabled={!selected || busy}
            onClick={() =>
              selected &&
              void guard(async () => {
                const next = await stopRun(selected);
                setDetail(next);
              })
            }
          >
            停止运行
          </button>
          <span
            className={`rounded-full px-2.5 py-1 text-[11px] font-medium ${
              health === "ready"
                ? "border border-emerald-200 bg-emerald-50 text-emerald-800"
                : health === "nokey"
                  ? "border border-amber-200 bg-amber-50 text-amber-800"
                  : health === "down"
                    ? "border border-rose-200 bg-rose-50 text-rose-800"
                    : "bg-slate-100 text-slate-500"
            }`}
          >
            {health === "down" && "后端未连接"}
            {health === "nokey" && "未配置 API Key"}
            {health === "ready" && "模型就绪"}
            {health === "unknown" && "检查连接..."}
          </span>
        </div>
      </header>

      {attention && tab !== "chat" && (
        <button
          className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-left text-xs font-medium text-amber-900"
          onClick={() => {
            setTab("chat");
            setAgent("efango");
            setFocusMessage(messages.filter((item) => item.proactive).at(-1)?.id ?? null);
            setAttention(null);
          }}
        >
          ● Efango 有新消息找你（点击查看详情）
        </button>
      )}
      {error && (
        <div className="flex items-center justify-between border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-800">
          <span>{error}</span>
          <button className="underline" onClick={() => setError("")}>
            关闭
          </button>
        </div>
      )}
      {detail?.model_status?.map((item) => (
        <div
          key={`${item.agent}-${item.step}-${item.reason}`}
          className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-950"
        >
          步骤「{item.step}」（{item.agent}）需要模型，已停止生成。原因：{item.reason}
        </div>
      ))}

      <div className="grid min-h-0 flex-1 grid-cols-[270px_minmax(0,1fr)_300px]">
        <aside className="flex min-h-0 flex-col overflow-auto border-r border-line bg-white p-3">
          <form
            className="mb-3 space-y-2 rounded-md border border-slate-200 bg-slate-50/70 p-2.5"
            onSubmit={(event) => {
              event.preventDefault();
              if (!title.trim()) return;
              void guard(async () => {
                const created = await createCase(title.trim(), newCaseType);
                setTitle("");
                setSelected(created.id);
                setTab("dossier");
                await refreshLists();
              });
            }}
          >
            <div className="text-[11px] font-semibold text-[#1f3a5f]">新建真实维权案件</div>
            <input
              className="w-full rounded border border-line bg-white px-2.5 py-1.5 text-xs"
              placeholder="输入案件名称（如：张三与XX公司争议）"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
            <div className="flex gap-1.5">
              <select
                className="min-w-0 flex-1 rounded border border-line bg-white px-2 py-1 text-xs text-slate-700"
                value={newCaseType}
                onChange={(e) => setNewCaseType(e.target.value as CaseType)}
              >
                <option value="wage_arrears">欠薪 / 劳务费定性</option>
                <option value="illegal_dismissal">违法解除 (2N)</option>
                <option value="overtime_no_contract">加班 / 未签合同</option>
                <option value="general_labor">综合劳动争议</option>
              </select>
              <button className="shrink-0 rounded bg-navy px-3 py-1 text-xs font-medium text-white">
                建档
              </button>
            </div>
          </form>

          <div className="mb-1.5 text-[11px] font-medium text-slate-500">案卷列表 ({cases.length})</div>
          <ul className="space-y-1">
            {cases.map((item) => (
              <li key={item.id}>
                <button
                  className={`w-full rounded-md border px-2.5 py-2 text-left text-xs transition ${
                    selected === item.id
                      ? "border-[#1f3a5f]/40 bg-slate-100"
                      : "border-transparent hover:bg-slate-50"
                  }`}
                  onClick={() => {
                    setSelected(item.id);
                    setAgent("efango");
                    setFocusEvidenceId(null);
                  }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium text-slate-900">{item.title}</span>
                    {item.unread_count > 0 && (
                      <span className="rounded-full bg-navy px-1.5 py-0.5 text-[10px] text-white">
                        {item.unread_count}
                      </span>
                    )}
                  </div>
                  <div className="mt-1 flex items-center justify-between text-[11px] text-slate-500">
                    <span>{CASE_TYPE_LABEL[item.case_type] || item.case_type}</span>
                    <span>{STATUS_LABEL[item.status] || item.status}</span>
                  </div>
                </button>
              </li>
            ))}
          </ul>

          {detail && (
            <div className="mt-5 border-t border-slate-100 pt-3">
              <div className="mb-1.5 text-[11px] font-medium text-slate-500">办案阶段路径</div>
              <ol className="space-y-1 text-xs">
                {STAGES.map((stage) => (
                  <li
                    key={stage}
                    className={detail.lifecycle_stage === stage ? "font-semibold text-navy" : "text-slate-500"}
                  >
                    {detail.lifecycle_stage === stage ? "● " : "○ "}
                    {stage}
                  </li>
                ))}
              </ol>
            </div>
          )}
        </aside>

        <main className="flex min-h-0 flex-col">
          <div className="flex flex-wrap gap-1.5 border-b border-line bg-white px-3 py-2 text-xs">
            {(
              [
                ["chat", "客户对话"],
                ["war", "内部讨论室"],
                ["dossier", "案卷与交付物"],
                ["search", "全卷与法条检索"],
                ["hearing", "模拟庭审预演"],
                ["audit", "审计与策略"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                className={`rounded-md px-3 py-1.5 font-medium transition ${
                  tab === key ? "bg-navy text-white" : "text-slate-600 hover:bg-slate-100"
                }`}
                onClick={() => setTab(key)}
              >
                {label}
                {key === "war" && war.some((w) => w.disagreement) ? " !" : ""}
                {key === "dossier" && detail?.deliverables_ready ? " ✓" : ""}
              </button>
            ))}
          </div>

          <div className="min-h-0 flex-1 overflow-auto p-4">
            {tab === "search" ? (
              <SearchPanel caseId={selected} onJumpToHit={handleSearchJump} />
            ) : !detail ? (
              <div className="rounded-lg border border-slate-200 bg-white p-8 text-center shadow-sm">
                <h2 className="text-base font-semibold text-[#1f3a5f]">欢迎使用 A-leggo Efango 数字律所工作台</h2>
                <p className="mt-2 text-xs text-slate-600">
                  你可以在左上角新建案件并上传多格式材料（PDF / Word .docx / Excel .xlsx / CSV / Markdown），
                  也可以从右上角选择三类典型劳动争议演示案卷直接体验，或随时切换至「全卷与法条检索」查阅 57 条官方劳动法条文。
                </p>
              </div>
            ) : null}

            {detail && tab === "chat" && (
              <div>
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap gap-1.5">
                    {detail.agents.map((item) => (
                      <button
                        key={item.slug}
                        className={`rounded-md border px-2.5 py-1 text-xs ${
                          agent === item.slug
                            ? "border-navy bg-slate-50 font-medium text-navy"
                            : "border-line bg-white text-slate-600"
                        }`}
                        onClick={() => setAgent(item.slug)}
                      >
                        {item.display_name}
                        {item.origin === "spawned" ? " · Efango 创建" : ""}
                      </button>
                    ))}
                  </div>
                  {detail.status === "intake" && detail.evidence.length === 0 && (
                    <button
                      onClick={() => setTab("dossier")}
                      className="rounded border border-[#1f3a5f] px-2.5 py-1 text-xs font-medium text-[#1f3a5f] hover:bg-slate-50"
                    >
                      前往上传初始证据 →
                    </button>
                  )}
                </div>

                <div className="space-y-3">
                  {visibleMessages.map((item) => (
                    <article
                      key={item.id}
                      id={`msg-${item.id}`}
                      className={`rounded-lg border border-line bg-white p-3.5 text-sm shadow-sm ${
                        focusMessage === item.id ? "ring-2 ring-amber-300" : ""
                      }`}
                    >
                      <div className="mb-1 flex items-center gap-2 text-xs text-slate-500">
                        <span className="font-semibold text-slate-700">{item.sender_name}</span>
                        <span>{item.created_at}</span>
                        {item.proactive && (
                          <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-800">
                            主动联系
                          </span>
                        )}
                      </div>
                      <p className="whitespace-pre-wrap leading-relaxed text-slate-800">{item.body}</p>
                    </article>
                  ))}
                  {visibleMessages.length === 0 && (
                    <div className="rounded border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">
                      暂无沟通记录，请在“案卷与交付物”上传材料启动团队分析，或在下方给 Efango 留言。
                    </div>
                  )}
                </div>

                <form
                  className="mt-4 flex gap-2"
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (!draft.trim() || !selected) return;
                    const body = draft.trim();
                    setDraft("");
                    void guard(async () => {
                      await postMessage(selected, body, agent);
                    });
                  }}
                >
                  <input
                    className="flex-1 rounded-md border border-line bg-white px-3 py-2 text-sm"
                    placeholder={agent === "efango" ? "给 Efango 留言或补充说明..." : "向这名专员追问细节..."}
                    value={draft}
                    onChange={(event) => setDraft(event.target.value)}
                  />
                  <button className="rounded-md bg-navy px-4 py-2 text-sm font-medium text-white hover:bg-[#162b47]">
                    发送
                  </button>
                </form>
              </div>
            )}

            {detail && tab === "war" && (
              <div className="space-y-3">
                <div className="flex items-center justify-between rounded-md border border-line bg-white px-3 py-2 text-xs">
                  <span className="text-slate-600">专员协同分析与对抗合议记录 ({displayedWar.length})</span>
                  <label className="flex cursor-pointer items-center gap-1.5 text-slate-700">
                    <input
                      type="checkbox"
                      checked={onlyDisagreements}
                      onChange={(e) => setOnlyDisagreements(e.target.checked)}
                    />
                    仅看分歧与质疑条目
                  </label>
                </div>
                {displayedWar.map((item) => (
                  <article
                    key={item.id}
                    className={`rounded-lg border bg-white p-3.5 text-sm shadow-sm ${
                      item.disagreement ? "border-rose-200" : "border-line"
                    }`}
                  >
                    <div className="mb-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                      <span className="font-semibold text-slate-800">{item.sender_name}</span>
                      <span>{item.created_at}</span>
                      {item.disagreement && (
                        <span className="rounded border border-rose-200 bg-rose-50 px-1.5 py-0.5 text-[11px] font-medium text-rose-800">
                          {item.disagreement_tag || "分歧质疑"}
                        </span>
                      )}
                    </div>
                    <p className="whitespace-pre-wrap leading-relaxed text-slate-800">{item.body}</p>
                  </article>
                ))}
                {displayedWar.length === 0 && (
                  <p className="rounded border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">
                    暂无符合条件的内部讨论室消息。
                  </p>
                )}
              </div>
            )}

            {detail && tab === "dossier" && (
              <DossierView
                detail={detail}
                analytics={analytics}
                deliverables={deliverables}
                focusEvidenceId={focusEvidenceId}
                onClearFocusEvidence={() => setFocusEvidenceId(null)}
                onRefresh={async () => {
                  if (selected) {
                    await refreshCase(selected);
                    await refreshLists();
                  }
                }}
                guard={guard}
              />
            )}

            {detail && tab === "hearing" && (
              <MockHearingPanel
                detail={detail}
                drills={drills}
                onDrillsUpdated={(next) => setDrills(next)}
              />
            )}

            {detail && tab === "audit" && (
              <StrategyAuditPanel
                caseId={detail.id}
                audit={audit}
                rules={rules}
                onRefresh={async () => {
                  if (selected) await refreshCase(selected);
                  await refreshLists();
                }}
                guard={guard}
              />
            )}
          </div>
        </main>

        <aside className="overflow-auto border-l border-line bg-white p-3 text-sm">
          <h2 className="mb-2 text-xs font-semibold text-[#1f3a5f]">你的法律团队</h2>
          <ul className="space-y-2">
            {detail?.agents.map((item) => (
              <li key={item.id} className="rounded-md border border-line p-2.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-slate-900">{item.display_name}</span>
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600">
                    {RUNTIME_LABEL[item.runtime] || item.runtime}
                  </span>
                </div>
                <div className="mt-0.5 text-xs text-slate-500">{item.role}</div>
                {item.origin === "spawned" && (
                  <div className="mt-0.5 text-[11px] text-navy">由 {item.created_by === "user" ? "你" : "Efango"} 创建</div>
                )}
                {item.last_task_status === "done" && <div className="mt-0.5 text-[11px] text-slate-400">本轮已完成</div>}
                {item.origin === "spawned" && item.status === "active" && (
                  <button
                    className="mt-1 text-xs text-slate-600 underline"
                    onClick={() =>
                      selected &&
                      void guard(async () => {
                        await retireBot(selected, item.id);
                        if (selected) await refreshCase(selected);
                      })
                    }
                  >
                    停用
                  </button>
                )}
              </li>
            ))}
          </ul>

          <h2 className="mb-2 mt-4 text-xs font-semibold text-[#1f3a5f]">案件工作进度</h2>
          {BARS.map((label) => {
            const value = detail?.progress?.[label] ?? 0;
            return (
              <div key={label} className="mb-2">
                <div className="flex justify-between text-xs text-slate-500">
                  <span>{label}</span>
                  <span>{value}%</span>
                </div>
                <div className="mt-0.5 h-1.5 rounded bg-slate-100">
                  <div className="h-1.5 rounded bg-navy transition-all" style={{ width: `${value}%` }} />
                </div>
              </div>
            );
          })}

          <h2 className="mb-2 mt-4 text-xs font-semibold text-[#1f3a5f]">等待你处理的事项</h2>
          {detail?.origin === "demo" && detail.status === "waiting_user" && (
            <button
              className="mb-2 w-full rounded bg-navy px-2.5 py-1.5 text-xs font-medium text-white hover:bg-[#162b47]"
              onClick={() => selected && void guard(async () => { await submitSupplement(selected); })}
            >
              提交本场景演示补充包
            </button>
          )}
          {detail?.actions
            .filter((item) => item.status === "open")
            .map((item) => (
              <form
                key={item.id}
                className="mb-2 rounded-md border border-amber-200 bg-amber-50/40 p-2.5"
                onSubmit={(event) => {
                  event.preventDefault();
                  const form = event.currentTarget;
                  const note = (form.elements.namedItem("note") as HTMLTextAreaElement).value;
                  const file = (form.elements.namedItem("file") as HTMLInputElement).files?.[0];
                  if (!selected) return;
                  void guard(async () => {
                    if (file) await uploadEvidence(selected, file);
                    await submitAction(selected, item.id, note);
                  });
                }}
              >
                <div className="text-xs font-semibold text-slate-900">{item.title}</div>
                <p className="mt-1 text-xs text-slate-600">{item.detail}</p>
                <textarea
                  name="note"
                  className="mt-2 w-full rounded border border-line bg-white p-1.5 text-xs"
                  rows={2}
                  placeholder="补充说明或文字答复..."
                />
                {item.required_kind === "file" && (
                  <input
                    name="file"
                    type="file"
                    accept=".pdf,.docx,.xlsx,.csv,.tsv,.txt,.md,.json"
                    className="mt-1.5 w-full text-xs"
                  />
                )}
                <button className="mt-2 rounded bg-navy px-2.5 py-1 text-xs text-white">提交并唤醒团队</button>
              </form>
            ))}
          {detail && detail.actions.every((item) => item.status !== "open") && (
            <p className="text-xs text-slate-500">当前没有待办。</p>
          )}
        </aside>
      </div>
    </div>
  );
}
