"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createCase,
  bootstrapChat,
  bootstrapChatWithFiles,
  createBotFromTemplate,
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
  listPracticeAreas,
  listRules,
  loadDemo,
  markRead,
  postMessage,
  resumeRun,
  startCaseAnalysis,
  streamChatMessage,
  retireBot,
  stopRun,
  submitAction,
  submitSupplement,
  updateCaseRegion,
  uploadEvidence,
  uploadEvidenceBatch,
  type ChatOptions,
  type BotRoutine,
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
  type PracticeArea,
  type ChatMessage,
  type DeliverablesResponse,
  type DemoScenario,
  type HearingDrill,
  type StrategyRule,
  type StreamEvent,
} from "@/lib/types";
import { DossierView } from "./DossierView";
import { MockHearingPanel } from "./MockHearingPanel";
import { SearchPanel } from "./SearchPanel";
import { StrategyAuditPanel } from "./StrategyAuditPanel";
import { CaseDraftPanel } from "./CaseDraftPanel";
import { MessengerView } from "./MessengerView";
import { BotRoutineManager } from "./BotRoutineManager";
import { BotSkillManager } from "./BotSkillManager";
import { BotGroupsPanel } from "./BotGroupsPanel";
import { AgentMemoryPanel } from "./AgentMemoryPanel";
import { BotDesktopView } from "./BotDesktopView";
import { ConnectorManager } from "./ConnectorManager";
import { DevicePairingPanel } from "./DevicePairingPanel";
import { TeamPackManager } from "./TeamPackManager";
import { NotificationSettingsPanel } from "./NotificationSettingsPanel";

type Tab = "chat" | "war" | "groups" | "memory" | "dossier" | "computer" | "connectors" | "devices" | "search" | "hearing" | "audit" | "team" | "notifications";

const REGION_OPTIONS = [
  ["UNSET", "未设置（仅全国法）"],
  ["CN", "全国 / 地点待细化"],
  ["GD", "广东省（深圳请单独选择）"],
  ["440300", "深圳市"],
  ["330100", "杭州市（地方规则待核）"],
  ["310000", "上海市（地方规则待核）"],
] as const;

export function Workspace() {
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [scenarios, setScenarios] = useState<DemoScenario[]>([]);
  const [selectedScenario, setSelectedScenario] = useState("wage_arrears");
  const [selected, selectCase] = useState<string | null>(null);
  const selection = useRef<string | null>(null);
  const fetchNumber = useRef(0);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [attachments, setAttachments] = useState<Record<string, File[]>>({});
  const draftKey = selected ?? "new";
  const draft = drafts[draftKey] ?? "";
  const stagedFiles = attachments[draftKey] ?? [];
  function setDraft(value: string) {
    setDrafts((prev) => ({ ...prev, [draftKey]: value }));
  }
  function setStagedFiles(files: File[]) {
    setAttachments((prev) => ({ ...prev, [draftKey]: files }));
  }
  function setSelected(id: string | null) {
    if (selection.current === id) return;
    selection.current = id;
    selectCase(id);
    setDetail(null);
    setDeliverables(null);
    setMessages([]);
    setWar([]);
    setAnalytics(null);
    setDrills([]);
    setAudit([]);
    setBotRoutines([]);
    setActivityEvents([]);
    setFileUploadStatus("");
    setChatError(null);
  }
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [analytics, setAnalytics] = useState<CaseAnalytics | null>(null);
  const [deliverables, setDeliverables] = useState<DeliverablesResponse | null>(null);
  const [drills, setDrills] = useState<HearingDrill[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [war, setWar] = useState<ChatMessage[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [rules, setRules] = useState<StrategyRule[]>([]);
  const [activityEvents, setActivityEvents] = useState<StreamEvent[]>([]);
  const [activityHistoryIncomplete, setActivityHistoryIncomplete] = useState(false);

  const [tab, setTab] = useState<Tab>("chat");
  const [messengerMode, setMessengerMode] = useState(true);
  const [agent, setAgent] = useState("efango");
  const [computerBotSlug, setComputerBotSlug] = useState("efango");
  const [chatPending, setChatPending] = useState(false);
  const [taskActionPending, setTaskActionPending] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [guide, setGuide] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [analysisStatus, setAnalysisStatus] = useState("");
  const [fileUploadStatus, setFileUploadStatus] = useState("");
  const [botSkills, setBotSkills] = useState<BotSkillOption[]>([]);
  const [botTemplates, setBotTemplates] = useState<BotTemplateOption[]>([]);
  const [botRoutines, setBotRoutines] = useState<BotRoutine[]>([]);
  const [routineManagerOpen, setRoutineManagerOpen] = useState(false);
  const [skillManagerOpen, setSkillManagerOpen] = useState(false);
  const [teamPackOpen, setTeamPackOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [areas, setAreas] = useState<PracticeArea[]>([]);
  const [newArea, setNewArea] = useState("labor_dispute");
  const [newCaseType, setNewCaseType] = useState("wage_arrears");
  const [newPartyRole, setNewPartyRole] = useState("plaintiff_applicant");
  const formArea = areas.find((area) => area.slug === newArea);
  const [newRegionCode, setNewRegionCode] = useState("UNSET");
  const [health, setHealth] = useState<"unknown" | "down" | "ready" | "nokey">("unknown");
  const [error, setError] = useState("");
  const [attention, setAttention] = useState<string | null>(null);
  const [focusMessage, setFocusMessage] = useState<string | null>(null);
  const [focusEvidenceId, setFocusEvidenceId] = useState<string | null>(null);
  const [onlyDisagreements, setOnlyDisagreements] = useState(false);
  const [busy, setBusy] = useState(false);
  const [mobileWorkbenchOpen, setMobileWorkbenchOpen] = useState(false);
  const [mobileWorkbenchSection, setMobileWorkbenchSection] = useState<"cases" | "team">("cases");

  const refreshLists = useCallback(async () => {
    const [nextCases, nextRules] = await Promise.all([listCases(), listRules()]);
    setCases(nextCases);
    setRules(nextRules);
  }, []);

  const refreshCase = useCallback(async (caseId: string) => {
    if (caseId !== selection.current) return null;
    const ticket = ++fetchNumber.current;
    const [nextDetail, nextMessages, nextWar, nextAudit, nextAnalytics, nextDrills] = await Promise.all([
      getCase(caseId),
      getMessages(caseId),
      getWarRoom(caseId),
      getAudit(caseId),
      fetchCaseAnalytics(caseId),
      fetchMockHearing(caseId),
    ]);
    if (ticket !== fetchNumber.current || caseId !== selection.current) return null;
    setDetail(nextDetail);
    setMessages(nextMessages);
    setWar(nextWar);
    setAudit(nextAudit);
    setAnalytics(nextAnalytics);
    setDrills(nextDrills);
    if (nextDetail.deliverables_ready) {
      const docs = await getDeliverables(caseId);
      if (ticket === fetchNumber.current && caseId === selection.current) setDeliverables(docs);
    } else {
      setDeliverables(null);
    }
    return nextDetail;
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        const [status, scList, skills, templates, practiceAreas] = await Promise.all([
          getHealth(),
          listDemoScenarios().catch(() => [] as DemoScenario[]),
          listBotSkills().catch(() => [] as BotSkillOption[]),
          listBotTemplates().catch(() => [] as BotTemplateOption[]),
          listPracticeAreas(),
        ]);
        setHealth(status.llm_configured ? "ready" : "nokey");
        if (scList.length) setScenarios(scList);
        setBotSkills(skills);
        setBotTemplates(templates);
        setAreas(practiceAreas);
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
      .then((rows) => { if (selection.current === selected) setBotRoutines(rows); })
      .catch(() => { if (selection.current === selected) setBotRoutines([]); });
  }, [selected]);

  useEffect(() => {
    if (!selected) return;
    setActivityEvents([]);
    setActivityHistoryIncomplete(false);
    let refreshTimer: number | undefined;
    void refreshCase(selected)
      .then(() => refreshLists())
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "加载失败"));
    const stop = subscribeCase(
      selected,
      (event) => {
        if (selection.current !== selected) return;
        if (event.case_id === selected) {
          setActivityEvents((current) => {
            if (event.id !== null && current.some((item) => item.id === event.id)) return current;
            const next = [...current, event];
            return next.length > 500 ? next.slice(-500) : next;
          });
        }
        // Replayed events can arrive in bursts. Refresh the dossier once per batch.
        if (refreshTimer !== undefined) return;
        refreshTimer = window.setTimeout(() => {
          refreshTimer = undefined;
          void refreshCase(selected).then((next) => {
            if (tab !== "chat" && next && next.unread_count > 0) setAttention("Efango 有新消息找你");
            return refreshLists();
          }).catch(() => setError("会话更新失败，请重新打开会话。"));
        }, 120);
      },
      async () => {
        setActivityHistoryIncomplete(true);
        setDetail((current) => (current ? { ...current, progress: {} } : current));
        await refreshCase(selected);
        await refreshLists();
      },
    );
    return () => { window.clearTimeout(refreshTimer); stop(); };
  }, [selected, refreshCase, refreshLists, tab]);

  useEffect(() => {
    if (!messengerMode) return;
    const refreshInbox = () => {
      if (!document.hidden) void listCases().then(setCases).catch(() => undefined);
    };
    const timer = window.setInterval(refreshInbox, 15000);
    window.addEventListener("focus", refreshInbox);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refreshInbox);
    };
  }, [messengerMode]);

  useEffect(() => {
    if ((messengerMode || tab === "chat") && selected && detail?.id === selected && detail.unread_count > 0) {
      const read = () => {
        if (document.hidden || selection.current !== selected) return;
        void markRead(selected).then(() => refreshLists()).catch(() => setError("已读状态同步失败"));
      };
      read();
      setAttention(null);
      document.addEventListener("visibilitychange", read);
      return () => document.removeEventListener("visibilitychange", read);
    }
  }, [messengerMode, tab, selected, detail?.id, detail?.unread_count, detail?.last_message_at, refreshLists]);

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

  async function handleBotSubmit(options: ChatOptions) {
    const raw = draft.trim() || (stagedFiles.length ? "请整理这批材料，标出需要确认的内容。" : "");
    if (!raw || chatPending) return;
    const skillMatch = options.mode === "model" && raw.match(/^\/([a-z0-9][a-z0-9_-]{1,39})(?:\s+|$)/i) || null;
    const skillSlug = skillMatch?.[1];
    const skill = skillSlug ? botSkills.find((item) => item.slug === skillSlug) : undefined;
    const question = skillMatch ? raw.slice(skillMatch[0].length).trim() : raw;
    const messageBody = question || (skill ? `请执行“${skill.title}”技能。` : raw);
    setDraft("");
    setChatError(null);
    setAnalysisStatus("");
    setStreamingText("");
    setFileUploadStatus("");
    setChatPending(true);
    let activeCaseId = selected;
    let userMessageSaved = false;
    const filesToAttach = selected ? [] : stagedFiles;
    const handlers = {
      onMeta: (meta: { case_id: string; user_message_id: string; agent_slug: string; agent_name: string }) => {
        activeCaseId = meta.case_id;
        userMessageSaved = true;
        setAgent(meta.agent_slug);
        if (!selected) {
          setSelected(meta.case_id);
          if (filesToAttach.length > 0) {
            setStagedFiles([]);
            setFileUploadStatus(`已随首条消息提交 ${filesToAttach.length} 份材料`);
          }
          void refreshLists();
        }
      },
      onDelta: (piece: string) => setStreamingText((current) => current + piece),
    };
    try {
      if (selected) {
        if (stagedFiles.length) {
          const uploaded = await uploadEvidenceBatch(selected, stagedFiles, options.mode !== "model");
          clearStagedBotFiles();
          setFileUploadStatus(`已上传 ${uploaded.uploaded_count} 份，可检索 ${uploaded.parsed_count} 份`);
        }
        await streamChatMessage(selected, messageBody, skillSlug, handlers, options);
      } else if (filesToAttach.length > 0) {
        await bootstrapChatWithFiles(messageBody, skillSlug, filesToAttach, handlers, newRegionCode, options);
      } else await bootstrapChat(messageBody, skillSlug, handlers, newRegionCode, options);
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
    if (files.length === 0) return;
    const batch = [...stagedFiles, ...files];
    if (batch.length > 10) {
      setChatError("一次最多添加 10 份材料。");
      return;
    }
    const tooLarge = batch.find((file) => file.size > 20 * 1024 * 1024);
    if (tooLarge) {
      setChatError(`《${tooLarge.name}》超过单文件 20MiB 限制。`);
      return;
    }
    if (batch.reduce((sum, file) => sum + file.size, 0) > 40 * 1024 * 1024) {
      setChatError("一次上传的文件总量不能超过 40MiB。");
      return;
    }
    setStagedFiles(batch);
    setFileUploadStatus("");
    setChatError(null);
  }

  async function refreshBotRoutines() {
    if (!selected) return;
    setBotRoutines(await listCaseBotRoutines(selected));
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

  function handleBotCaseSelect(caseId: string) {
    setSelected(caseId);
    setMessengerMode(true);
    setTab("chat");
    setAgent("efango");
    setAnalysisStatus("");
    setFocusMessage(null);
    setFocusEvidenceId(null);
    setAttention(null);
  }

  function handleNewBotChat() {
    setSelected(null);
    setMessengerMode(true);
    setTab("chat");
    setAgent("efango");
    setAnalysisStatus("");
    setFocusMessage(null);
    setFocusEvidenceId(null);
    setAttention(null);
  }

  function removeStagedBotFile(index: number) {
    const next = stagedFiles.filter((_, currentIndex) => currentIndex !== index);
    setStagedFiles(next);
    setFileUploadStatus(next.length ? `已暂存 ${next.length} 份材料。` : "");
  }

  function clearStagedBotFiles() {
    setStagedFiles([]);
    setFileUploadStatus("");
  }

  async function handleBotTaskAction(action: "stop" | "resume") {
    if (!selected || taskActionPending) return;
    setTaskActionPending(true);
    setChatError(null);
    try {
      const next = action === "stop" ? await stopRun(selected) : await resumeRun(selected);
      setDetail(next);
      await refreshCase(selected);
      await refreshLists();
    } catch (reason) {
      setChatError(reason instanceof Error ? reason.message : "任务状态更新失败");
    } finally {
      setTaskActionPending(false);
    }
  }

  async function handleBotStartAnalysis() {
    if (!selected || taskActionPending) return;
    setTaskActionPending(true);
    setChatError(null);
    setAnalysisStatus("正在提交团队分析…");
    try {
      await startCaseAnalysis(selected);
      await refreshCase(selected);
      await refreshLists();
      setAnalysisStatus("专员团队已接手分析。你可以在聊天中继续补充案情，或查看上方进度。");
    } catch (reason) {
      setAnalysisStatus("");
      setChatError(reason instanceof Error ? reason.message : "启动团队分析失败");
    } finally {
      setTaskActionPending(false);
    }
  }

  async function handleCaseDeleted() {
    setDraft("");
    setStagedFiles([]);
    setSelected(null);
    setDetail(null);
    setAnalytics(null);
    setDeliverables(null);
    setDrills([]);
    setMessages([]);
    setWar([]);
    setAudit([]);
    setBotRoutines([]);
    setTab("chat");
    setFocusEvidenceId(null);
    await refreshLists();
  }

  function openMobileWorkbench(section: "cases" | "team") {
    setMobileWorkbenchSection(section);
    setMobileWorkbenchOpen(true);
  }

  function selectMobileWorkbenchCase(caseId: string) {
    setSelected(caseId);
    setAgent("efango");
    setFocusEvidenceId(null);
    setAnalysisStatus("");
    setMobileWorkbenchOpen(false);
  }

  const enabledRoutineCount = botRoutines.filter((routine) => routine.enabled).length;
  const routineSummary = enabledRoutineCount
    ? `${enabledRoutineCount} 项巡检已启用`
    : "尚未启用巡检任务";

  if (messengerMode) {
    return (
      <div className="relative h-screen min-h-0 bg-[#fafbfc]">
        <MessengerView
          guide={guide}
          setGuide={setGuide}
          recentCases={cases}
          selectedCaseId={selected}
          onSelectCase={handleBotCaseSelect}
          onNewChat={handleNewBotChat}
          messages={messages}
          activityEvents={activityEvents}
          activityHistoryIncomplete={activityHistoryIncomplete}
          draft={draft}
          setDraft={setDraft}
          onSubmit={(options) => void handleBotSubmit(options)}
          drafts={drafts}
          areas={areas}
          regionCode={newRegionCode}
          regionOptions={REGION_OPTIONS}
          onRegion={setNewRegionCode}
          service={health}
          detail={detail}
          onPanel={(target) => { setMessengerMode(false); setTab(target); }}
          draftPanel={detail && <>{error && <p role="alert" className="text-sm text-red-700">{error}</p>}<CaseDraftPanel key={detail.id} detail={detail} guard={guard} messages={messages} modelReady={health === "ready"}
            onRefresh={async () => { await refreshCase(detail.id); }} /></>}
          pending={chatPending || taskActionPending || busy}
          streamingText={streamingText}
          error={chatError}
          analysisStatus={analysisStatus}
          agents={(detail?.agents || [])
            .filter((item) => item.status === "active")
            .map((item) => ({
              slug: item.slug,
              displayName: item.display_name,
              role: item.role,
              runtime: item.runtime,
              progress: item.progress,
            }))}
          skills={botSkills.map((skill) => ({ slug: skill.slug, name: skill.title, description: skill.description }))}
          templates={botTemplates}
          hasCase={!!selected}
          modelReady={health === "ready"}
          caseStatus={detail?.status}
          lifecycleStage={detail?.lifecycle_stage}
          caseProgress={detail?.progress}
          halted={detail?.halted}
          deliverablesReady={detail?.deliverables_ready}
          onStopTask={() => void handleBotTaskAction("stop")}
          onStartAnalysis={() => void handleBotStartAnalysis()}
          onResumeTask={() => void handleBotTaskAction("resume")}
          onOpenDeliverables={() => {
            setMessengerMode(false);
            setTab("dossier");
          }}
          onFiles={handleBotFileUpload}
          stagedFiles={stagedFiles}
          onRemoveStagedFile={removeStagedBotFile}
          onClearStagedFiles={clearStagedBotFiles}
          fileUploadStatus={fileUploadStatus}
          routineSummary={routineSummary}
          onCreateBot={handleCreateBot}
          onManageSkills={() => setSkillManagerOpen(true)}
          onManageRoutines={() => {
            if (!selected) {
              setChatError("先发送第一句话创建案卷，再设置定时巡检。");
              return;
            }
            setRoutineManagerOpen(true);
          }}
          onOpenWorkbench={() => {
            setMessengerMode(false);
            setTab("dossier");
          }}
        />
        {routineManagerOpen && selected && (
          <BotRoutineManager
            caseId={selected}
            onClose={() => setRoutineManagerOpen(false)}
            onUpdated={() => {
              void refreshBotRoutines();
            }}
          />
        )}
        {skillManagerOpen && (
          <BotSkillManager
            onClose={() => setSkillManagerOpen(false)}
            onUpdated={() => {
              void listBotSkills().then(setBotSkills).catch(() => undefined);
            }}
          />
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
                  草稿可导出
                </span>
              )}
              {detail.halted && (
                <span className="rounded-full bg-amber-50 px-2 py-0.5 text-amber-800">已停止</span>
              )}
            </div>
          )}
        </div>

        {detail ? (
          <label className="flex items-center gap-1.5 text-[11px] text-slate-600">
            <span>事项所在地</span>
            <select
              className="max-w-[190px] rounded border border-line bg-white px-2 py-1 text-xs text-slate-700"
              value={detail.region_code || "UNSET"}
              disabled={busy}
              onChange={(event) => {
                const regionCode = event.target.value;
                void guard(async () => {
                  await updateCaseRegion(detail.id, regionCode);
                  await Promise.all([refreshCase(detail.id), refreshLists()]);
                });
              }}
            >
              {REGION_OPTIONS.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
            </select>
          </label>
        ) : (
          <label className="flex items-center gap-1.5 text-[11px] text-slate-600">
            <span>新聊天地点</span>
            <select
              className="max-w-[190px] rounded border border-line bg-white px-2 py-1 text-xs text-slate-700"
              value={newRegionCode}
              onChange={(event) => setNewRegionCode(event.target.value)}
            >
              {REGION_OPTIONS.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
            </select>
          </label>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <button
            className="rounded border border-line bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            onClick={() => setMessengerMode(true)}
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

      {detail && (
        <div className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-950">
          <p>{detail.local_coverage_notice}</p>
          {detail.region_reanalysis_required && (
            <p className="mt-1 font-semibold">
              案件地点已变更：旧法规引文已标为待重新检索，原方案和申请书已失效。
              {detail.status === "intake"
                ? "请先核对材料，再启动完整团队分析。"
                : detail.halted || detail.status === "failed"
                  ? "地点重检尚未完成，当前运行已停止；请继续或重新启动完整团队分析。"
                  : "地点重检正在进行；在新的法规检索与独立审查结束前，聊天和群聊不会给出新的法律结论。"}
            </p>
          )}
        </div>
      )}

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

      <div className="grid min-h-0 min-w-0 flex-1 grid-cols-1 lg:grid-cols-[270px_minmax(0,1fr)_300px]">
        <aside className="hidden min-h-0 flex-col overflow-auto border-r border-line bg-white p-3 lg:flex">
          <form
            className="mb-3 space-y-2 rounded-md border border-slate-200 bg-slate-50/70 p-2.5"
            onSubmit={(event) => {
              event.preventDefault();
              if (!title.trim()) return;
              void guard(async () => {
                const created = await createCase(title.trim(), newCaseType, "", newRegionCode, newArea, newPartyRole);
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
            <select
              className="w-full rounded border border-line bg-white px-2 py-1 text-xs"
              value={newArea}
              aria-label="业务领域"
              onChange={(event) => {
                const area = areas.find((candidate) => candidate.slug === event.target.value);
                if (!area) return;
                setNewArea(area.slug);
                setNewCaseType(area.default_case_type);
                setNewPartyRole(Object.keys(area.party_roles)[0]);
              }}
            >
              {areas.map((area) => <option key={area.slug} value={area.slug}>{area.display_name}</option>)}
            </select>
            <select
              className="w-full rounded border border-line bg-white px-2 py-1 text-xs"
              value={newPartyRole}
              aria-label="我方立场"
              onChange={(event) => setNewPartyRole(event.target.value)}
            >
              {Object.entries(formArea?.party_roles ?? {}).map(([role, label]) =>
                <option key={role} value={role}>{label}</option>
              )}
            </select>
            <div className="flex gap-1.5">
              <select
                className="min-w-0 flex-1 rounded border border-line bg-white px-2 py-1 text-xs text-slate-700"
                value={newCaseType}
                aria-label="案件类型"
                onChange={(e) => setNewCaseType(e.target.value)}
              >
                {Object.entries(formArea?.case_type_labels ?? {}).map(([kind, label]) =>
                  <option key={kind} value={kind}>{label}</option>
                )}
              </select>
              <button className="shrink-0 rounded bg-navy px-3 py-1 text-xs font-medium text-white">
                建档
              </button>
            </div>
            <select
              className="w-full rounded border border-line bg-white px-2 py-1.5 text-xs text-slate-700"
              aria-label="案件地点"
              value={newRegionCode}
              onChange={(event) => setNewRegionCode(event.target.value)}
            >
              {REGION_OPTIONS.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
            </select>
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
                    setAnalysisStatus("");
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

        <main className="flex min-h-0 min-w-0 flex-col">
          <div className="flex shrink-0 items-center gap-2 border-b border-line bg-white px-3 py-2 lg:hidden">
            <button
              type="button"
              onClick={() => openMobileWorkbench("cases")}
              className="min-h-10 rounded-md border border-line bg-white px-3 text-xs font-medium text-slate-700"
            >
              案件列表
            </button>
            <button
              type="button"
              onClick={() => openMobileWorkbench("team")}
              disabled={!detail}
              className="min-h-10 rounded-md border border-line bg-white px-3 text-xs font-medium text-slate-700 disabled:opacity-50"
            >
              待办与团队{detail?.actions.some((item) => item.status === "open") ? " · 有待办" : ""}
            </button>
          </div>
          <div className="sticky top-0 z-10 flex shrink-0 flex-nowrap gap-1.5 overflow-x-auto border-b border-line bg-white px-3 py-2 text-xs">
            {(
              [
                ["chat", "客户对话"],
                ["war", "内部讨论室"],
                ["groups", "Bot 群聊"],
                ["memory", "Bot 记忆"],
                ["dossier", "案卷与交付物"],
                ["computer", "Bot 隔离电脑"],
                ["connectors", "MCP / OAuth"],
                ["devices", "手机配对"],
                ["search", "全卷与法条检索"],
                ["hearing", "模拟庭审预演"],
                ["audit", "审计与策略"],
                ["team", "团队模板"],
                ["notifications", "外部通知"],
              ] as const
            ).map(([key, label]) => {
              const caseRequired = ["war", "groups", "memory", "dossier", "computer", "connectors", "devices", "hearing", "audit", "team"].includes(key);
              return (
              <button
                key={key}
                disabled={caseRequired && !detail}
                className={`shrink-0 whitespace-nowrap rounded-md px-3 py-1.5 font-medium transition disabled:cursor-not-allowed disabled:opacity-40 ${
                  tab === key ? "bg-navy text-white" : "text-slate-600 hover:bg-slate-100"
                }`}
                onClick={() => setTab(key)}
              >
                {label}
                {key === "war" && war.some((w) => w.disagreement) ? " !" : ""}
                {key === "dossier" && detail?.deliverables_ready ? " ✓" : ""}
              </button>
              );
            })}
          </div>

          <div className="min-h-0 flex-1 overflow-auto p-4">
            {tab === "search" ? (
              <SearchPanel caseId={selected} onJumpToHit={handleSearchJump} />
            ) : tab === "notifications" ? (
              <NotificationSettingsPanel />
            ) : !detail ? (
              <div className="rounded-lg border border-slate-200 bg-white p-8 text-center shadow-sm">
                <h2 className="text-base font-semibold text-[#1f3a5f]">欢迎使用 A-leggo Efango 数字律所工作台</h2>
                <p className="mt-2 text-xs text-slate-600">
                  你可以在左上角新建案件并上传多格式材料（PDF / Word .docx / Excel .xlsx / CSV / Markdown / 图片）。
                  也可以从右上角选择三类典型劳动争议演示案卷直接体验，或随时切换至「全卷与法条检索」查阅按案件地点筛选的劳动法条文和覆盖提示。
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

            {detail && tab === "groups" && <BotGroupsPanel caseId={detail.id} agents={detail.agents} />}

            {detail && tab === "memory" && <AgentMemoryPanel caseId={detail.id} agents={detail.agents} />}

            {detail && tab === "computer" && (() => {
              const selectedBot = detail.agents.find((item) => item.slug === computerBotSlug) || detail.agents[0];
              return (
                <div className="space-y-4">
                  <label className="block max-w-xl text-xs font-semibold text-slate-600">
                    案卷内 Bot
                    <select
                      value={selectedBot?.slug || ""}
                      onChange={(event) => setComputerBotSlug(event.target.value)}
                      className="mt-1 w-full rounded-lg border border-line bg-white px-3 py-2 text-sm"
                    >
                      {detail.agents.map((item) => <option key={item.slug} value={item.slug}>{item.display_name} · {item.slug}</option>)}
                    </select>
                  </label>
                  {selectedBot ? (
                    <BotDesktopView caseId={detail.id} botSlug={selectedBot.slug} botName={selectedBot.display_name} />
                  ) : <p className="rounded-xl border border-dashed border-slate-300 p-5 text-sm text-slate-600">此案卷没有可用 Bot。</p>}
                </div>
              );
            })()}

            {detail && tab === "connectors" && <ConnectorManager caseId={detail.id} agents={detail.agents} />}

            {detail && tab === "devices" && <DevicePairingPanel caseId={detail.id} />}

            {detail && tab === "team" && (
              <div className="space-y-4">
                <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
                  <h2 className="text-base font-semibold text-[#1f3a5f]">团队模板</h2>
                  <p className="mt-2 text-xs leading-relaxed text-slate-600">
                    一个 Markdown + YAML 文件就能导入整支团队：Bot、群聊、快捷技能与巡检。
                    模板只携带团队结构，不携带密钥、对话记录、记忆、审批、电脑访问或模型设置。
                    导入后 Bot 不会自动开工，巡检保持暂停，需要你手动启用。
                  </p>
                  <button
                    type="button"
                    onClick={() => setTeamPackOpen(true)}
                    className="mt-3 rounded-md bg-navy px-4 py-2 text-xs font-medium text-white hover:opacity-90"
                  >
                    打开团队模板
                  </button>
                </div>
                {teamPackOpen ? (
                  <TeamPackManager
                    caseId={detail.id}
                    caseTitle={detail.title}
                    practiceArea={detail.practice_area}
                    onClose={() => setTeamPackOpen(false)}
                    onImported={() => {
                      if (selected) void refreshCase(selected);
                    }}
                  />
                ) : null}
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
                onCaseDeleted={handleCaseDeleted}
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

        <aside className="hidden overflow-auto border-l border-line bg-white p-3 text-sm lg:block">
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
                  <div className="mt-0.5 text-[11px] text-navy">
                    由 {item.created_by === "user"
                      ? "你"
                      : detail?.agents.find((agent) => agent.slug === item.created_by)?.display_name || item.created_by} 创建
                    {item.created_by !== "user" && item.created_by !== "efango" ? " · 子 Bot" : ""}
                  </div>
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
                    accept=".pdf,.docx,.xlsx,.csv,.tsv,.txt,.md,.json,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp,.heic,.heif"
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

      {mobileWorkbenchOpen && (
        <div className="fixed inset-0 z-50 lg:hidden" role="presentation">
          <button
            type="button"
            className="absolute inset-0 h-full w-full bg-slate-950/40"
            aria-label="关闭工作台侧栏"
            onClick={() => setMobileWorkbenchOpen(false)}
          />
          <section
            className="absolute inset-y-0 left-0 flex w-[min(94vw,440px)] flex-col overflow-y-auto bg-white p-4 pb-[max(env(safe-area-inset-bottom),1rem)] shadow-2xl"
            role="dialog"
            aria-modal="true"
            aria-labelledby="mobile-workbench-title"
          >
            <header className="flex items-start justify-between gap-3 border-b border-slate-100 pb-3">
              <div>
                <h2 id="mobile-workbench-title" className="text-sm font-semibold text-slate-900">
                  案件与协作
                </h2>
                <p className="mt-1 text-[11px] text-slate-500">切换案件，查看待办并联系专员团队。</p>
              </div>
              <button
                type="button"
                onClick={() => setMobileWorkbenchOpen(false)}
                className="min-h-10 min-w-10 rounded-lg text-slate-500 hover:bg-slate-100"
                aria-label="关闭侧栏"
              >
                ✕
              </button>
            </header>

            <div className="mt-3 grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => setMobileWorkbenchSection("cases")}
                className={`min-h-10 rounded-lg border px-3 text-xs font-semibold ${mobileWorkbenchSection === "cases" ? "border-navy bg-slate-100 text-navy" : "border-slate-200 text-slate-600"}`}
              >
                案件列表
              </button>
              <button
                type="button"
                onClick={() => setMobileWorkbenchSection("team")}
                disabled={!detail}
                className={`min-h-10 rounded-lg border px-3 text-xs font-semibold disabled:opacity-50 ${mobileWorkbenchSection === "team" ? "border-navy bg-slate-100 text-navy" : "border-slate-200 text-slate-600"}`}
              >
                待办与团队
                {detail?.actions.some((item) => item.status === "open") ? " · 待办" : ""}
              </button>
            </div>

            {error && <p className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800" role="alert">{error}</p>}

            {mobileWorkbenchSection === "cases" ? (
              <div className="mt-4 space-y-2">
                <button
                  type="button"
                  onClick={() => {
                    handleNewBotChat();
                    setMobileWorkbenchOpen(false);
                  }}
                  className="min-h-11 w-full rounded-lg bg-navy px-3 text-left text-xs font-semibold text-white"
                >
                  ＋ 开始新聊天案件
                </button>
                {cases.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => selectMobileWorkbenchCase(item.id)}
                    aria-current={selected === item.id ? "page" : undefined}
                    className={`w-full rounded-lg border px-3 py-2.5 text-left ${selected === item.id ? "border-[#1f3a5f]/40 bg-slate-100" : "border-slate-200 bg-white"}`}
                  >
                    <span className="flex items-start justify-between gap-2">
                      <span className="min-w-0">
                        <span className="block truncate text-xs font-semibold text-slate-800">{item.title}</span>
                        <span className="mt-1 block text-[10px] text-slate-500">
                          {CASE_TYPE_LABEL[item.case_type] || item.case_type} · {STATUS_LABEL[item.status] || item.status}
                        </span>
                      </span>
                      {item.unread_count > 0 && (
                        <span className="shrink-0 rounded-full bg-navy px-1.5 py-0.5 text-[10px] text-white">{item.unread_count}</span>
                      )}
                    </span>
                  </button>
                ))}
                {cases.length === 0 && <p className="py-8 text-center text-xs text-slate-400">还没有案件。</p>}
              </div>
            ) : (
              <div className="mt-4 space-y-5">
                <section>
                  <h3 className="mb-2 text-xs font-semibold text-amber-900">等待你处理的事项</h3>
                  {detail?.origin === "demo" && detail.status === "waiting_user" && (
                    <button
                      type="button"
                      disabled={busy}
                      className="mb-2 min-h-10 w-full rounded-lg bg-navy px-3 text-xs font-semibold text-white disabled:opacity-50"
                      onClick={() => selected && void guard(async () => {
                        await submitSupplement(selected);
                        await refreshCase(selected);
                      })}
                    >
                      {busy ? "正在提交…" : "提交本场景演示补充包"}
                    </button>
                  )}
                  {detail?.actions.filter((item) => item.status === "open").map((item) => (
                    <form
                      key={item.id}
                      className="mb-2 rounded-lg border border-amber-200 bg-amber-50/40 p-3"
                      onSubmit={(event) => {
                        event.preventDefault();
                        const form = event.currentTarget;
                        const note = (form.elements.namedItem("note") as HTMLTextAreaElement).value;
                        const file = (form.elements.namedItem("file") as HTMLInputElement | null)?.files?.[0];
                        if (!selected) return;
                        void guard(async () => {
                          if (file) await uploadEvidence(selected, file);
                          await submitAction(selected, item.id, note);
                          await refreshCase(selected);
                          await refreshLists();
                        });
                      }}
                    >
                      <div className="text-xs font-semibold text-slate-900">{item.title}</div>
                      <p className="mt-1 text-xs leading-5 text-slate-600">{item.detail}</p>
                      <textarea
                        name="note"
                        className="mt-2 w-full rounded border border-line bg-white p-2 text-xs"
                        rows={2}
                        placeholder="补充说明或文字答复..."
                      />
                      {item.required_kind === "file" && (
                        <input
                          name="file"
                          type="file"
                          accept=".pdf,.docx,.xlsx,.csv,.tsv,.txt,.md,.json,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp,.heic,.heif"
                          className="mt-2 w-full text-xs"
                        />
                      )}
                      <button disabled={busy} className="mt-2 min-h-10 w-full rounded-lg bg-navy px-3 text-xs font-semibold text-white disabled:opacity-50">
                        {busy ? "正在提交…" : "提交并唤醒团队"}
                      </button>
                    </form>
                  ))}
                  {detail && detail.actions.every((item) => item.status !== "open") && (
                    <p className="rounded-lg border border-dashed border-slate-200 p-3 text-center text-xs text-slate-500">当前没有待办。</p>
                  )}
                </section>

                <section className="border-t border-slate-100 pt-4">
                  <h3 className="mb-2 text-xs font-semibold text-slate-800">你的法律团队</h3>
                  <ul className="space-y-2">
                    {detail?.agents.map((item) => (
                      <li key={item.id} className="rounded-lg border border-slate-200 p-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-slate-800">{item.display_name}</span>
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">{RUNTIME_LABEL[item.runtime] || item.runtime}</span>
                        </div>
                        <p className="mt-1 text-[11px] text-slate-500">{item.role}</p>
                      </li>
                    ))}
                  </ul>
                </section>

                <section className="border-t border-slate-100 pt-4">
                  <h3 className="mb-2 text-xs font-semibold text-slate-800">案件工作进度</h3>
                  {BARS.map((label) => {
                    const value = detail?.progress?.[label] ?? 0;
                    return (
                      <div key={label} className="mb-2">
                        <div className="flex justify-between text-[11px] text-slate-500"><span>{label}</span><span>{value}%</span></div>
                        <div className="mt-1 h-1.5 rounded bg-slate-100"><div className="h-1.5 rounded bg-navy transition-all" style={{ width: `${value}%` }} /></div>
                      </div>
                    );
                  })}
                </section>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
