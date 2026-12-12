"use client";

import { useEffect, useRef, useState } from "react";
import type { CaseSummary } from "@/lib/types";

const paths = {
  search: "M20.5 20.5 16 16 M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0",
  plus: "M12 4v16M4 12h16",
  share: "M12 15V2m-5 5 5-5 5 5M4 12v8a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-8",
  back: "m15 5-7 7 7 7",
  close: "M6 6l12 12M6 18 18 6",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  down: "M12 3v17m-6-6 6 6 6-6",
  send: "M12 21V4m-7 7 7-7 7 7",
  mic: "M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4",
  wave: "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
  menu: "M4 12h.1m7.9 0h.1m7.9 0h.1",
  file: "M5 2h9l5 5v15H5zM14 2v6h5M9 13h6M9 17h4",
  check: "m5 12 4 4L19 6",
  pin: "m9 4 11 0-3 4v5l2 3H5l2-3V8L4 4zM12 16v5",
};

export function Icon({ name, size = 20 }: { name: keyof typeof paths; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth={name === "menu" ? 3.5 : 1.85} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={paths[name]} />
  </svg>;
}

const colors = ["#4185f6", "#54ba78", "#8861f4", "#ee5550", "#47b6a8", "#f39b3d", "#488bdc"];
const shapes = [
  "M51 2C80 2 98 25 98 55S74 98 49 98 2 76 2 50 23 2 51 2",
  "M20 12Q24-2 41 6C67 16 95 36 97 60C100 88 64 99 37 97 7 94 3 74 10 47Z",
  "M19 11Q25-1 41 7Q80 20 96 47Q105 63 73 81Q40 100 17 98Q0 97 4 72Z",
  "M3 52Q-1 29 23 14Q60-9 73 14Q102 60 97 76Q90 97 40 98Q13 96 3 52",
];
export function BotFace({ index = 0, size = 42, star = false }: { index?: number; size?: number; star?: boolean }) {
  return <svg width={size} height={size} viewBox="0 0 100 100" aria-hidden="true" className="ef-face">
    <path fill={colors[index % colors.length]} d={shapes[index % shapes.length]} />
    <g transform={`rotate(-31 ${index % 4 === 2 ? "44 32" : "67 31"})`} stroke="white" strokeWidth="9" strokeLinecap="round">
      <path opacity=".86" d={index % 4 === 2 ? "M34 27v13" : "M58 25v15"}/>
      <path opacity=".66" d={index % 4 === 2 ? "M53 27v13" : "M78 25v15"}/>
    </g>
    {star && <><circle cx="84" cy="85" r="16" fill="#ef9b37" stroke="white" strokeWidth="4"/>
      <path fill="white" d="m84 77 3 5 5 1-4 4 1 5-5-2-5 2 1-5-4-4 6-1z"/></>}
  </svg>;
}

type Collections = { names: string[]; assignment: Record<string, string> };
const storageKey = "efango.inbox.groups.v1";

export function Inbox({ cases, selected, drafts, choose, newChat, close, statute, switchBot, workbench, disabled }: {
  cases: CaseSummary[]; selected: string | null; drafts: Record<string, string>;
  choose: (id: string) => void; newChat: (type?: string) => void; close: () => void;
  statute: boolean; switchBot: (law: boolean) => void; workbench: () => void; disabled: boolean;
}) {
  const [groups, setGroups] = useState<Collections>({ names: [], assignment: {} });
  const [warning, warn] = useState("");
  const [search, setSearch] = useState(false);
  const [query, setQuery] = useState("");
  const [unread, setUnread] = useState(false);
  const [organize, setOrganize] = useState(false);
  const [name, setName] = useState("");
  const [collapsed, setCollapsed] = useState<string[]>([]);

  useEffect(() => {
    try {
      const value = JSON.parse(localStorage.getItem(storageKey) || "null");
      if (Array.isArray(value?.names) && value.names.every((n: unknown) => typeof n === "string") && value.assignment) setGroups(value);
    } catch { warn("无法读取此浏览器的分组"); }
  }, []);
  function save(next: Collections) {
    setGroups(next);
    try { localStorage.setItem(storageKey, JSON.stringify(next)); }
    catch { warn("当前浏览器无法保存分组，刷新后将重置"); }
  }
  const items = [...cases].sort((a,b) => (b.last_message_at || b.updated_at).localeCompare(a.last_message_at || a.updated_at));
  const shown = items.filter(item => (!unread || item.unread_count > 0) &&
    [item.title, item.last_message, item.practice_area_name, drafts[item.id], item.summary].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const count = items.filter(item => item.unread_count > 0).length;
  return <aside className="ef-inbox" aria-label="会话列表">
    <div className="ef-toolbar">
      {search && <input autoFocus type="search" placeholder="搜索会话或最近消息" aria-label="搜索会话或最近消息"
        value={query} onChange={event => setQuery(event.target.value)} />}
      <button className="ef-round" aria-label={search ? "关闭搜索" : "搜索会话"} onClick={() => { setSearch(!search); setQuery(""); }}>
        <Icon name={search ? "close" : "search"} /></button>
      <button className="ef-round" aria-label="新建会话" title="新建会话" disabled={disabled}
        onClick={() => {setUnread(false); setSearch(false); setQuery(""); newChat();}}><Icon name="plus" size={23}/></button>
      <button className="ef-mobile ef-round" aria-label="返回聊天" onClick={close}><Icon name="close"/></button>
    </div>
    <div className="ef-scroll">
      <div className="ef-favorites">
        {[false,true].map(law => <button key={Number(law)} disabled={disabled} aria-pressed={statute === law}
          onClick={() => switchBot(law)}><BotFace size={68} index={law ? 14 : 0} star={!law}/>
          {law ? "法条检索" : "Efango"}</button>)}
      </div>
      <div className="ef-caption"><button onClick={() => setOrganize(!organize)}>{organize ? "完成分组" : groups.names.length ? "管理分组" : "新建分组"}</button>
        {Boolean(count || unread) && <button className="ef-link" onClick={() => setUnread(!unread)}>{unread ? "查看全部" : `未读 ${count}`}</button>}
      </div>
      {organize && <div className="ef-organize">
        <form onSubmit={event => {
          event.preventDefault();
          const title = name.trim();
          if (!title || groups.names.includes(title) || title === "未分组") return;
          save({...groups, names:[...groups.names, title]}); setName("");
        }}>
          <input placeholder="分组名称" maxLength={24} value={name} onChange={event => setName(event.target.value)}/>
          <button className="ef-link" disabled={!name.trim() || groups.names.includes(name.trim()) || name.trim() === "未分组"}>创建</button>
        </form>
        仅保存在此浏览器。移除分组会将会话移回未分组。
      </div>}
      {warning && <p role="alert">{warning}</p>}
      {drafts.new && <button className="ef-row" disabled={disabled} onClick={() => newChat()}>
        <BotFace/><span><b>新会话</b><small>草稿：{drafts.new}</small></span></button>}
      {[...groups.names, ""].map(group => {
        const rows = shown.filter(item => (groups.assignment[item.id] || "") === group);
        if (!rows.length && !organize) return null;
        const hidden = collapsed.includes(group) && !query && !unread && !organize;
        return <section key={group}>
          <div className="ef-caption">
            <button aria-expanded={!hidden} onClick={() => setCollapsed(hidden ? collapsed.filter(v => v !== group) : [...collapsed, group])}>
              {group || "未分组"}{hidden && ` · ${rows.length}`}</button>
            {organize && group && <button onClick={() => save({
              names: groups.names.filter(v => v !== group),
              assignment: Object.fromEntries(Object.entries(groups.assignment).filter(([,v]) => v !== group)),
            })}>移除分组</button>}
          </div>
          {!hidden && rows.map(item => {
            const index = 1 + (item.id.charCodeAt(0) + item.id.charCodeAt(3)) % 25;
            const preview = item.last_message?.replace(/^本地整理[^\n]*\n+(请对照原件检查是否齐全\n)?/, "")
              .replace(/^本地查法[^\n]*\n+/, "").replace(/\s+/g, " ");
            return <div key={item.id} className="ef-item">
              <button className="ef-row" aria-current={selected === item.id} disabled={disabled} onClick={() => choose(item.id)}>
                <BotFace index={index}/><span><b>{item.title}</b>
                  <small>{drafts[item.id] ? "草稿：" + drafts[item.id] : preview || item.summary || item.practice_area_name}</small></span>
                {item.unread_count > 0 && <i aria-label={`${item.unread_count} 条未读`}/>}
              </button>
              {organize && <select aria-label={`移动会话 ${item.title}`} value={groups.assignment[item.id] || ""}
                onChange={event => save({...groups, assignment:{...groups.assignment, [item.id]:event.target.value}})}>
                <option value="">未分组</option>
                {groups.names.map(v => <option key={v}>{v}</option>)}</select>}
            </div>;
          })}
        </section>;
      })}
      {!shown.length && (query || unread) && <p className="ef-caption">没有匹配的会话</p>}
      {!cases.length && !query && !unread && <section>
        <div className="ef-caption">开始维权</div>
        {[
          ["行政复议", "处罚、信息公开与履职答复", "administrative_reconsideration"],
          ["劳动权益", "欠薪、解除合同与加班记录", "general_labor"],
          ["社会保障", "社保缴费、待遇与工伤", "social_security"],
          ["消费纠纷", "退换货、退款与协商记录", "civil_property_consumer"],
          ["其他个人权益", "整理经过与办理材料", "general_legal"],
        ].map(([title,desc,kind],i) => <button className="ef-row" key={kind} disabled={disabled} onClick={() => newChat(kind)}>
          <BotFace index={i+1}/><span><b>{title}</b><small>{desc}</small></span></button>)}
      </section>}
    </div>
    <footer><button className="ef-work" disabled={disabled} onClick={workbench}>
      <BotFace index={3} size={36}/>专业工作台<Icon name="grid"/></button></footer>
  </aside>;
}

// Capture an attachment on device, without sending speech to browser recognition services.
export function Recorder({ attach, disabled, onError }: {
  attach: (file: File) => void; disabled: boolean; onError: (error: string) => void;
}) {
  const recording = useRef<MediaRecorder | null>(null);
  const onAttach = useRef(attach);
  useEffect(() => { onAttach.current = attach; }, [attach]);
  const [active, setActive] = useState(false);
  const [asking, setAsking] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      const current = recording.current;
      if (current) {
        current.onstop = null;
        if (current.state !== "inactive") current.stop();
        current.stream.getTracks().forEach(t => t.stop());
      }
    };
  }, []);
  async function toggle() {
    if (recording.current?.state === "recording") { recording.current.stop(); return; }
    let stream: MediaStream | undefined;
    setAsking(true);
    try {
      const type = ["audio/mp4", "audio/webm;codecs=opus"].find(v => MediaRecorder.isTypeSupported(v));
      if (!type || !navigator.mediaDevices) throw Error();
      stream = await navigator.mediaDevices.getUserMedia({audio:true});
      if (!alive.current) { stream.getTracks().forEach(t => t.stop()); return; }
      const recorder = new MediaRecorder(stream, {mimeType:type});
      recording.current = recorder;
      const chunks: Blob[] = [];
      recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
      recorder.onstop = () => {
        recorder.stream.getTracks().forEach(t => t.stop());
        setActive(false);
        if (chunks.length) onAttach.current(new File(chunks, `录音-${Date.now()}.${type.includes("mp4") ? "m4a" : "webm"}`, { type }));
        else onError("录音为空，请重新录制。");
      };
      recorder.start();
      setActive(true);
      window.setTimeout(() => { if (recorder.state === "recording") recorder.stop(); }, 300000);
    } catch {
      stream?.getTracks().forEach(t => t.stop());
      onError("无法录音，请检查麦克风权限和安全连接，或添加已有录音。");
    } finally { setAsking(false); }
  }
  return <button className={active ? "ef-record" : "ef-mic"} title="录音最多 5 分钟，停止后作为附件，发送时上传" aria-label={active ? "停止录音并添加" : "添加录音"}
    disabled={disabled || asking} onClick={() => void toggle()}>{active ? "停止录音" : <Icon name="mic" size={19}/>}</button>;
}
