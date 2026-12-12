"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { ChatOptions } from "@/lib/api";
import type { CaseDetail, PracticeArea } from "@/lib/types";
import { BotFace, Icon, Inbox, Recorder } from "./MessengerParts";
import "./messenger.css";
import { BARS, STATUS_LABEL, type CaseSummary, type ChatMessage, type StreamEvent } from "@/lib/types";
import { MarkdownDoc } from "./MarkdownDoc";
import { TaskActivityTimeline } from "./TaskActivityTimeline";

export type MessengerAgentOption = {
  slug: string;
  displayName: string;
  role?: string;
  runtime?: string;
  progress?: number;
};

export type MessengerSkillOption = {
  slug: string;
  name: string;
  description?: string;
};

export type MessengerTemplateOption = {
  slug: string;
  name: string;
  role: string;
};

export type MessengerViewProps = {
  recentCases: CaseSummary[];
  selectedCaseId: string | null;
  onSelectCase: (caseId: string) => void;
  onNewChat: () => void;
  messages: ChatMessage[];
  activityEvents: StreamEvent[];
  activityHistoryIncomplete?: boolean;
  draft: string;
  setDraft: (value: string) => void;
  onSubmit: (options: ChatOptions) => void;
  drafts: Record<string, string>;
  guide: boolean;
  setGuide: (active: boolean) => void;
  detail: CaseDetail | null;
  areas: PracticeArea[];
  regionCode: string;
  regionOptions: ReadonlyArray<readonly [string,string]>;
  onRegion: (region: string) => void;
  service: "unknown" | "down" | "ready" | "nokey";
  onPanel: (panel: "dossier" | "search" | "groups" | "computer" | "notifications" | "devices") => void;
  draftPanel: ReactNode;
  pending?: boolean;
  streamingText?: string;
  error?: string | null;
  agents: MessengerAgentOption[];
  skills: MessengerSkillOption[];
  onFiles: (files: File[]) => void | Promise<void>;
  stagedFiles: File[];
  onRemoveStagedFile: (index: number) => void;
  onClearStagedFiles: () => void;
  fileUploadStatus?: string;
  analysisStatus?: string;
  routineSummary?: string;
  templates: MessengerTemplateOption[];
  hasCase?: boolean;
  modelReady?: boolean;
  caseStatus?: string;
  lifecycleStage?: string;
  caseProgress?: Record<string, number>;
  halted?: boolean;
  deliverablesReady?: boolean;
  onStopTask: () => void;
  onStartAnalysis: () => void;
  onResumeTask: () => void;
  onOpenDeliverables: () => void;
  onCreateBot: (slug: string) => void | Promise<void>;
  onManageRoutines: () => void;
  onManageSkills: () => void;
  onOpenWorkbench: () => void;
};

type Completion =
  | { kind: "agent"; from: number; to: number; query: string }
  | { kind: "skill"; from: number; to: number; query: string }
  | null;

function findCompletion(value: string, cursor: number): Completion {
  const before = value.slice(0, cursor);
  const at = before.match(/(?:^|\s)@([\w一-龥-]*)$/u);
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

function formatCaseDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (date.toDateString() === today.toDateString()) return "今天";
  if (date.toDateString() === yesterday.toDateString()) return "昨天";
  return date.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
}

function formatFileSize(value: number): string {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function downloadChat(messages: ChatMessage[]) {
  const text = messages.map(m => `${m.created_at}  ${m.sender_name}\n${m.body}`).join("\n\n");
  const url = URL.createObjectURL(new Blob([text], {type:"text/plain;charset=utf-8"}));
  const a = document.createElement("a");
  a.href = url;
  a.download = "维权会话记录.txt";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Reply({message}: {message: ChatMessage}) {
  if (message.sender === "本地查法" || message.sender === "本地整理") {
    return <>{message.body.split("\n\n").map((part,i) => <p key={i}>
      {part.split("\n").map((line,j) => <span key={j}>{j > 0 && <br/>}
        {message.sender === "本地查法" && /^https:\/\/(?:[\w.-]+\.)?gov\.cn\//.test(line)
          ? <a href={line} className="ef-link" rel="noreferrer" target="_blank">查看官方来源 ↗</a> : line}</span>)}
    </p>)}</>;
  }
  return <MarkdownDoc content={message.body}/>;
}

type Panel = "tools" | "team" | "drafts" | "export" | "files" | "new" | "activity" | "add";

export function MessengerView(props: MessengerViewProps) {
  const { recentCases, selectedCaseId, messages, draft, setDraft, pending, streamingText, agents, skills,
    stagedFiles, detail, areas, modelReady, hasCase, service, onPanel, activityEvents, halted, caseStatus } = props;
  const [panel, open] = useState<Panel | null>(null);
  const [mobile, setMobile] = useState(false);
  const [law, setLaw] = useState(false);
  const { guide, setGuide } = props;
  const [kind, setKind] = useState("");
  const [role, setRole] = useState("");
  const [dragging, setDragging] = useState(false);
  const [warn, setWarn] = useState("");
  const [cursor, setCursor] = useState(0);
  const [atBottom, setAtBottom] = useState(true);
  const [filter, setFilter] = useState("");
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const files = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const mode = law ? "statute" : guide || !modelReady ? "guide" : "model";
  const bot = law ? "法条检索" : "Efango";
  const area = areas.find(a => a.case_types.includes(kind));
  const active = recentCases.find(row => row.id === selectedCaseId) ?? detail;
  const currentType = active ? areas.find(a => a.slug === active.practice_area)?.case_type_labels[active.case_type] : "";
  const completion = useMemo(() => mode === "model" ? findCompletion(draft, cursor) : null, [draft,cursor,mode]);
  const matches = completion ? (completion.kind === "agent" ? agents.map(a => ({slug:a.slug, name:a.displayName})) : skills)
    .filter(item => (item.slug + item.name).toLowerCase().includes(completion.query)).slice(0,7) : [];
  const running = !halted && (["analyzing", "adversarial_review"].includes(caseStatus || "") ||
    agents.some(a => ["running","queued","waiting_dep"].includes(a.runtime || "")));
  const canSend = !!draft.trim() || stagedFiles.length > 0;
  const locked = !!pending || service === "down" || service === "unknown" || (!!hasCase && !detail);
  const filtered = filter ? messages.filter(m => m.body.toLowerCase().includes(filter.toLowerCase())) : messages;

  useEffect(() => {
    if (panel) dialog.current?.showModal();
    else dialog.current?.close();
  },[panel]);
  useEffect(() => {
    setWarn(""); setFilter(""); setAtBottom(true); setCursor(0); open(null);
  },[selectedCaseId]);
  useEffect(() => {
    if (atBottom && list.current) list.current.scrollTop = list.current.scrollHeight;
  },[messages.length, streamingText, pending, atBottom, filter, selectedCaseId]);
  useEffect(() => {
    const target = list.current;
    if (!target) return;
    const observer = new ResizeObserver(() => {
      if (atBottom) target.scrollTop = target.scrollHeight;
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, [atBottom]);
  useEffect(() => {
    if (input.current) {
      input.current.style.height = "auto";
      input.current.style.height = Math.min(input.current.scrollHeight, 160) + "px";
    }
  },[draft]);

  function pickKind(value:string) { setKind(value); setRole(""); }
  function select(id: string) {
    if (pending) return;
    setMobile(false); setLaw(false);
    props.onSelectCase(id);
  }
  function start(type?:string) {
    if (pending) return;
    setMobile(false); setLaw(false);
    props.onNewChat();
    if (type) pickKind(type);
    else if (!props.drafts.new) pickKind("");
    setFilter(""); setWarn("");
    input.current?.focus();
  }
  function switchBot(value:boolean) {
    setMobile(false); setLaw(value);
    open(null); input.current?.focus();
  }
  function insert(value:string) {
    const next = completion ? draft.slice(0,completion.from) + value + draft.slice(completion.to) : value + draft;
    const pos = (completion?.from ?? 0) + value.length;
    open(null); setDraft(next); setCursor(pos);
    requestAnimationFrame(() => { input.current?.focus(); input.current?.setSelectionRange(pos,pos); });
  }
  function submit() {
    if (locked || !canSend) return;
    if (law && !draft.trim()) {setWarn("请输入要检索的法规名或关键词。"); return;}
    setWarn(""); setFilter(""); setAtBottom(true);
    props.onSubmit({ mode, ...(!hasCase ? {case_type: kind || undefined, party_role: role || undefined} : {}) });
  }
  function addFiles(batch: File[]) {
    if (locked) return;
    setWarn(""); void props.onFiles(batch);
  }
  function upload() { open(null); files.current?.click(); }
  function go(target: Parameters<typeof onPanel>[0]) { open(null); onPanel(target); }
  const settings = <>
    <select aria-label="事项类型" value={kind} onChange={e => pickKind(e.target.value)}>
      <option value="">自动识别事项</option>
      {areas.map(a => <optgroup key={a.slug} label={a.display_name}>{Object.entries(a.case_type_labels).map(([key,label]) =>
        <option key={key} value={key}>{label}</option>)}</optgroup>)}
    </select>
    {area && <select aria-label="我方立场" value={role || Object.keys(area.party_roles)[0]} onChange={e => setRole(e.target.value)}>
      {Object.entries(area.party_roles).map(([key,label]) => <option key={key} value={key}>{label}</option>)}
    </select>}
    <select aria-label="事项所在地" value={props.regionCode} onChange={e => props.onRegion(e.target.value)}>
      {props.regionOptions.map(([code,label]) => <option key={code} value={code}>{label}</option>)}
    </select>
  </>;
  const labels = {tools:"会话工具", team:"协作团队", drafts:"文书与复核", export:"导出对话", files:"本案材料",
    new:"新会话设置", activity:"任务进度", add:"添加到会话"};
  const prompts = law ? ["《行政复议法》第23条","《劳动合同法》第38条","《民法典》第188条"] :
    ["我收到了一份行政处罚决定书，","我申请政府信息公开后，","我想先协商解决，"];
  return <div className={`ef-messenger ${mobile ? "ef-list-open" : ""}`}>
    <Inbox cases={recentCases} selected={selectedCaseId} drafts={props.drafts} choose={select}
      newChat={start} close={() => setMobile(false)} statute={law} switchBot={switchBot}
      workbench={props.onOpenWorkbench} disabled={!!pending}/>
    <main className="ef-thread"
      onDragOver={e => { e.preventDefault(); if (!locked) setDragging(true); }}
      onDragLeave={e => { if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget)) setDragging(false); }}
      onDrop={e => { e.preventDefault(); setDragging(false); addFiles(Array.from(e.dataTransfer.files)); }}>
      {dragging && <div className="ef-drop">松开添加材料，发送后上传</div>}
      <header className="ef-heading">
        <div><button className="ef-round ef-mobile" aria-label="会话列表" onClick={() => setMobile(true)}><Icon name="back"/></button></div>
        <button className="ef-title" onClick={() => open("tools")} disabled={pending}><BotFace size={26} index={law ? 14 : 0}/>{bot}</button>
        <div>
          {messages.length > 0 && <button className="ef-round" aria-label="导出对话" title="导出对话" onClick={() => open("export")}><Icon name="share"/></button>}
          <button className="ef-round" aria-label="会话工具" title="会话工具" onClick={() => open("tools")} disabled={pending}><Icon name="menu"/></button>
        </div>
      </header>
      {filter && <button className="ef-link" onClick={() => setFilter("")}>{filtered.length} 条匹配 · 显示完整对话</button>}
      <div className="ef-history" ref={list} role="log" aria-label="会话消息"
        onScroll={e => { const el = e.currentTarget; setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 64); }}>
        {!messages.length && !pending && (!hasCase || detail) && <div className="ef-welcome">
          <BotFace index={law ? 14 : 0} size={76}/>
          <h1>{law ? "想查哪一条法律？" : "说说你遇到的事"}</h1>
          <p>{law ? "按当前事项检索本地法规库，查看条文和官方来源。" :
            "从一段经过、一张通知或一份回执开始。请先遮住无关的个人信息。"}</p>
          {!hasCase && <div className="ef-starters">{prompts.map((prompt,i) =>
            <button key={prompt} disabled={locked} onClick={() => {
              pickKind((law ? ["administrative_reconsideration","general_labor","civil_tort"] :
                ["administrative_reconsideration","administrative_reconsideration","general_legal"])[i]); insert(prompt);
            }}>{prompt.replace(/，$/, "…")}</button>)}</div>}
        </div>}
        {filtered.map((message, i) => {
          const mine = message.sender === "user";
          const previous = filtered[i-1];
          const divider = !previous || Date.parse(message.created_at) - Date.parse(previous.created_at) > 300000;
          return <article key={message.id} className={mine ? "ef-mine" : "ef-theirs"} title={formatTime(message.created_at)}>
            {divider && <time>{formatCaseDate(message.created_at)} {formatTime(message.created_at)}</time>}
            {!mine && !["efango","本地查法","本地整理"].includes(message.sender) && <small>{message.sender_name}</small>}
            <div className="ef-bubble">{mine ? message.body : <Reply message={message}/>}</div>
          </article>;
        })}
        {active?.practice_area === "administrative_litigation" && !filter && !pending &&
          messages[messages.length-1]?.sender === "本地整理" && <div className="ef-followups">
          {["申请期限", "复议前置"].map((label,i) => <button key={label} disabled={!!draft} onClick={() => {
            switchBot(true); insert(`《行政复议法》第${i ? 23 : 20}条`);
          }}><Icon name="search" size={15}/>{label}</button>)}
        </div>}
        {pending && <article className="ef-theirs"><div className="ef-bubble" role="status">{streamingText || "正在处理…"}</div></article>}
      </div>
      <footer className="ef-compose">
        {!atBottom && <button className="ef-bottom" onClick={() => setAtBottom(true)}><Icon name="down" size={16}/>最新消息</button>}
        {service === "down" && <p role="alert">无法连接本机服务，请检查后端并刷新页面。</p>}
        {(props.error || warn) && <p role="alert">{props.error || warn}</p>}
        {(props.fileUploadStatus || props.analysisStatus) && <small>{props.fileUploadStatus || props.analysisStatus}</small>}
        {stagedFiles.length > 0 && <div className="ef-files">
          {stagedFiles.map((f,i) => <button key={i} disabled={pending} onClick={() => props.onRemoveStagedFile(i)}>
            {f.name} · {formatFileSize(f.size)} ×</button>)}
          {stagedFiles.length > 1 && <button disabled={pending} onClick={props.onClearStagedFiles}>全部移除</button>}
        </div>}
        <div className="ef-context">
          {hasCase ? <>
            <button onClick={() => open("files")} disabled={locked} title={active?.title}>{currentType || active?.practice_area_name} · 材料 {detail?.evidence.filter(e => e.source_kind !== "user_chat_claim").length ?? 0}</button>
            {detail && Object.keys(detail.draft_sections).length > 0 && <button disabled={locked} onClick={() => open("drafts")}>文书与复核</button>}
            {props.deliverablesReady && <button onClick={props.onOpenDeliverables}>下载交付件</button>}
            {(running || halted || caseStatus === "waiting_user") && <button onClick={() => open("activity")}>
              {halted ? "已暂停" : running ? "处理中" : "待补件"}</button>}
          </> : <button onClick={() => open("new")}>{area?.case_type_labels[kind] || "自动识别事项"} ▾</button>}
          <button onClick={() => open("tools")} disabled={pending}>{law ? "本地查法" : mode === "guide" ? "本地整理 · 未用模型" : "AI 助手"} ▾</button>
        </div>
        {!!matches.length && <div className="ef-options">{matches.map(item => <button key={item.slug}
          onClick={() => insert(`${completion?.kind === "agent" ? "@" : "/"}${item.slug} `)}>{item.name} · {item.slug}</button>)}</div>}
        <div className="ef-input">
          <input ref={files} type="file" multiple hidden onChange={e => {addFiles(Array.from(e.target.files || [])); e.target.value = "";}}/>
          <button className="ef-plus" aria-label="添加到会话" title="添加材料或专员" disabled={locked} onClick={() => open("add")}><Icon name="plus" size={24}/></button>
          <textarea rows={1} ref={input} value={draft} disabled={locked} maxLength={12000} placeholder={`给 ${bot} 发消息`}
            onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {e.preventDefault(); submit();} }}
            onSelect={e => setCursor(e.currentTarget.selectionStart)}
            onChange={e => { setDraft(e.target.value); setCursor(e.target.selectionStart); }}
            onPaste={e => { if (e.clipboardData.files.length) { e.preventDefault(); addFiles(Array.from(e.clipboardData.files)); } }}/>
          <Recorder key={selectedCaseId || "new"} disabled={locked} attach={file => addFiles([file])} onError={setWarn}/>
          <button className="ef-send" title={canSend ? "发送" : "选择音视频材料"} aria-label={canSend ? "发送" : "选择音视频材料"} disabled={locked}
            onClick={canSend ? submit : () => { if (files.current) { files.current.accept = "audio/*,video/*"; upload(); files.current.accept = ""; } }}>
            <Icon name={canSend ? "send" : "wave"} size={21}/></button>
        </div>
      </footer>
    </main>
    <dialog ref={dialog} className={panel === "drafts" ? "ef-dialog ef-wide" : "ef-dialog"} aria-label={panel ? labels[panel] : ""}
      onCancel={() => open(null)} onClick={e => { if (e.target === dialog.current) open(null); }}>
      {panel && <div>
        <header><strong>{labels[panel]}</strong><button aria-label="关闭" onClick={() => open(null)}><Icon name="close"/></button></header>
        {panel === "tools" && <div className="ef-actions">
          {active && <><strong>{active.title}</strong><small>{currentType} · {active.party_role_name} · {active.region_label}</small>
            <form onSubmit={e => {e.preventDefault(); setFilter(String(new FormData(e.currentTarget).get("filter")).trim()); open(null);}}>
              <input type="search" placeholder="查找本次对话" name="filter" defaultValue={filter}/><button className="ef-link">查找</button>
            </form></>}
          <button onClick={() => {switchBot(false); setGuide(true);}}>本地整理 · 按规则列材料和日期线索</button>
          <button onClick={() => switchBot(true)}>法条检索 · 仅查当前领域</button>
          {modelReady ? <button onClick={() => { switchBot(false); setGuide(false); }}>AI 助手 · 将上下文发送给已配置的模型</button> :
            <small>本机未配置 LLM_API_KEY，可以使用本地整理和法条检索。录音转写另需本机 ASR 模型。</small>}
          {!hasCase && <button onClick={() => open("new")}>设置事项、立场和地区</button>}
          {hasCase && <>
            <button onClick={() => open("team")}>协作团队与群聊</button>
            <button onClick={() => open("activity")}>任务进度 · {props.routineSummary}</button>
            <button onClick={() => go("search")}>全卷与法条检索</button>
            <button onClick={() => go("computer")}>Bot 电脑</button>
            <button onClick={() => go("notifications")}>外部通知</button>
            <button onClick={() => go("devices")}>远程设备</button>
          </>}
          <button onClick={() => {open(null); props.onManageSkills();}}>管理快捷技能</button>
          <button onClick={props.onOpenWorkbench}>进入专业工作台</button>
        </div>}
        {panel === "new" && <div className="ef-actions">{settings}
          <small>首条消息建立独立案卷。自动识别仅参考首句关键词，多个事项建议分别选择类型并建档。</small>
          <button onClick={() => open(null)}>完成</button></div>}
        {panel === "export" && <div className="ef-actions">
          <p>对话可能含有个人信息。将完整记录保存为本机文本文件，分享前请脱敏。</p>
          <button onClick={() => {downloadChat(messages); open(null);}}>下载会话记录</button></div>}
        {panel === "add" && <div className="ef-actions">
          <button onClick={upload}>添加材料</button>
          <small>发送时上传，最多 10 份，每份 20 MiB，总计 40 MiB。支持拖放和粘贴图片。</small>
          {hasCase && <button onClick={() => open("files")}>查看本案材料</button>}
          {hasCase && <button onClick={() => open("team")}>点名专员或发起群聊</button>}
          {mode === "model" && skills.map(s => <button key={s.slug} onClick={() => insert("/" + s.slug + " ")}>{s.name}</button>)}
        </div>}
        {panel === "files" && detail && <div className="ef-actions">
          <strong>{detail.title}</strong>
          {detail.evidence.map(item => <details key={item.id}><summary>{item.filename} · {item.char_count || item.excerpt ? "查看摘录" : "未提取到文字"}</summary>
            <p>{item.excerpt || "请对照原件补充文字。"}</p></details>)}
          {detail.actions.filter(a => a.status === "open").map(a => <p key={a.id}>待补 · {a.title} {a.detail}</p>)}
          <button onClick={upload}>添加材料</button>
          <button onClick={() => go("dossier")}>查看原件、事实与办理要件</button></div>}
        {panel === "team" && <div className="ef-actions">
          <button onClick={() => go("groups")}>进入 Bot 群聊</button>
          {agents.map(a => <button key={a.slug} disabled={!modelReady} onClick={() => {
            switchBot(false); setGuide(false); insert("@" + a.slug + " ");
          }}>@{a.displayName} · {a.role}</button>)}
          {props.templates.map(t => <button key={t.slug} onClick={() => { open(null); void props.onCreateBot(t.slug); }}>添加 {t.name}</button>)}
        </div>}
        {panel === "activity" && <div className="ef-actions">
          <strong>{props.lifecycleStage} · {STATUS_LABEL[caseStatus || ""]}</strong>
          {BARS.map(key => <div key={key}>{key} · {props.caseProgress?.[key] ?? 0}%</div>)}
          {running && <button onClick={() => { open(null); props.onStopTask(); }}>暂停任务</button>}
          {!running && <button disabled={!modelReady} onClick={() => { open(null); halted ? props.onResumeTask() : props.onStartAnalysis(); }}>
            {halted ? "恢复任务" : "启动团队分析"}{!modelReady && "（需配置模型）"}</button>}
          <button onClick={() => {open(null); props.onManageRoutines();}}>管理定时巡检</button>
          <TaskActivityTimeline events={activityEvents} maxEvents={50} compact historyIncomplete={props.activityHistoryIncomplete}/>
        </div>}
        {panel === "drafts" && props.draftPanel}
      </div>}
    </dialog>
  </div>;
}
