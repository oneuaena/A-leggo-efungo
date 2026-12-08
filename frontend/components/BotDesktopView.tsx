"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent, type MouseEvent } from "react";
import { callBotDesktopTool, desktopControl, getBotDesktopScreenshot, type DesktopControl } from "@/lib/workstation-api";
import { BotComputerWorkspace } from "./BotComputerWorkspace";

type Props = { caseId: string; botSlug: string; botName?: string };
type ToolName = "click" | "type_text" | "press_key" | "hotkey" | "scroll";
type Point = { x: number; y: number };
type Panel = "desktop" | "computer";

function describeDesktopError(reason: unknown): string {
  const message = reason instanceof Error ? reason.message : "桌面操作请求失败。";
  if (/401|403|权限|unauthori[sz]ed|forbidden/i.test(message)) {
    return `当前没有访问此 Bot 隔离桌面的权限：${message}`;
  }
  if (/404|405|501|desktop|screenshot/i.test(message)) {
    return `此 Bot 的隔离桌面暂不可用，或桌面接口尚未启用：${message}`;
  }
  return message;
}

/** Screenshot and CUA controls for one case-scoped Bot desktop. */
export function BotDesktopView({ caseId, botSlug, botName }: Props) {
  const [panel, setPanel] = useState<Panel>("desktop");
  const [computerOpened, setComputerOpened] = useState(false);
  const [screenshotUrl, setScreenshotUrl] = useState("");
  const [screenSize, setScreenSize] = useState({ width: 0, height: 0 });
  const [lastPoint, setLastPoint] = useState<Point | null>(null);
  const [desktopError, setDesktopError] = useState("");
  const [desktopNotice, setDesktopNotice] = useState("");
  const [desktopAvailable, setDesktopAvailable] = useState(false);
  const [screenshotBusy, setScreenshotBusy] = useState(false);
  const [toolBusy, setToolBusy] = useState(false);
  const [control, setControl] = useState<DesktopControl>("bot");
  const [framesPerSecond, setFramesPerSecond] = useState(1);
  const [paused, setPaused] = useState(false);
  const [controlBusy, setControlBusy] = useState(false);
  const canControl = desktopAvailable && control === "human" && !controlBusy;
  const [typeText, setTypeText] = useState("");
  const [key, setKey] = useState("Return");
  const [hotkey, setHotkey] = useState("Control_L+L");
  const [scrollDirection, setScrollDirection] = useState<"up" | "down" | "left" | "right">("down");
  const [scrollPixels, setScrollPixels] = useState(400);
  const imageUrlRef = useRef("");
  const requestInProgress = useRef(false);

  const refreshScreenshot = useCallback(async (signal?: AbortSignal) => {
    if (requestInProgress.current) return;
    requestInProgress.current = true;
    setScreenshotBusy(true);
    try {
      const image = await getBotDesktopScreenshot(caseId, botSlug, signal);
      if (signal?.aborted) return;
      const nextUrl = URL.createObjectURL(image);
      const previousUrl = imageUrlRef.current;
      imageUrlRef.current = nextUrl;
      setScreenshotUrl(nextUrl);
      setDesktopAvailable(true);
      setDesktopError("");
      if (previousUrl) URL.revokeObjectURL(previousUrl);
    } catch (reason) {
      if (!signal?.aborted) {
        setDesktopError(describeDesktopError(reason));
        setDesktopAvailable(false);
        setScreenshotUrl("");
        setScreenSize({ width: 0, height: 0 });
        if (imageUrlRef.current) URL.revokeObjectURL(imageUrlRef.current);
        imageUrlRef.current = "";
      }
    } finally {
      requestInProgress.current = false;
      if (!signal?.aborted) setScreenshotBusy(false);
    }
  }, [botSlug, caseId]);

  useEffect(() => {
    setScreenshotUrl("");
    setScreenSize({ width: 0, height: 0 });
    setLastPoint(null);
    setDesktopError("");
    setDesktopNotice("");
    setDesktopAvailable(false);
    if (imageUrlRef.current) URL.revokeObjectURL(imageUrlRef.current);
    imageUrlRef.current = "";
    setPanel("desktop");
    setControl("bot");
    let active = true;
    void desktopControl(caseId, botSlug).then(({ control }) => {
      if (active) setControl(control);
    }).catch(() => undefined);
    return () => {
      active = false;
      if (imageUrlRef.current) URL.revokeObjectURL(imageUrlRef.current);
      imageUrlRef.current = "";
    };
  }, [botSlug, caseId]);

  useEffect(() => {
    if (paused || panel !== "desktop") return;
    const controller = new AbortController();
    void refreshScreenshot(controller.signal);
    const timer = window.setInterval(() => {
      if (!document.hidden) void refreshScreenshot(controller.signal);
    }, 1000 / framesPerSecond);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      setScreenshotBusy(false);
    };
  }, [framesPerSecond, panel, paused, refreshScreenshot]);

  async function toggleControl() {
    setControlBusy(true);
    setDesktopError("");
    try {
      const result = await desktopControl(caseId, botSlug, control === "human" ? "bot" : "human");
      setControl(result.control);
      setDesktopNotice(result.control === "human" ? "已取得人工控制。" : "已交还 Bot。");
    } catch (reason) {
      setDesktopError(describeDesktopError(reason));
    } finally {
      setControlBusy(false);
    }
  }

  const callTool = useCallback(async (tool_name: ToolName, args: Record<string, unknown>) => {
    if (!canControl) {
      setDesktopError("请先取得人工控制并读取桌面画面。");
      return;
    }
    setToolBusy(true);
    setDesktopError("");
    setDesktopNotice("");
    try {
      const result = await callBotDesktopTool(caseId, botSlug, { tool_name, arguments: args, require_human: true });
      setDesktopNotice(`${tool_name} 已发送到 ${botName || botSlug} 的隔离桌面。`);
      if (result !== undefined) {
        const display = typeof result === "string" ? result : JSON.stringify(result, null, 2);
        if (display) setDesktopNotice(`${tool_name} 已完成。${display.slice(0, 500)}`);
      }
      if (!paused) await refreshScreenshot();
    } catch (reason) {
      setDesktopError(describeDesktopError(reason));
    } finally {
      setToolBusy(false);
    }
  }, [botName, botSlug, caseId, canControl, paused, refreshScreenshot]);

  function clickScreen(event: MouseEvent<HTMLImageElement>) {
    const image = event.currentTarget;
    if (!canControl || !image.naturalWidth || !image.naturalHeight || !image.clientWidth || !image.clientHeight || toolBusy) return;
    const bounds = image.getBoundingClientRect();
    const x = Math.max(0, Math.min(image.naturalWidth - 1, Math.round((event.clientX - bounds.left) * image.naturalWidth / image.clientWidth)));
    const y = Math.max(0, Math.min(image.naturalHeight - 1, Math.round((event.clientY - bounds.top) * image.naturalHeight / image.clientHeight)));
    setLastPoint({ x, y });
    void callTool("click", { x, y, mouse_button: "left", click_count: 1 });
  }

  function submitTypeText(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!typeText || typeText.length > 4000) return;
    void callTool("type_text", { text: typeText });
    setTypeText("");
  }

  function submitHotkey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const keys = hotkey.split("+").map((part) => part.trim()).filter(Boolean);
    if (keys.length < 2 || keys.length > 4) {
      setDesktopError("快捷键需由 2 到 4 个按键名称组成，用 + 分隔。");
      return;
    }
    void callTool("hotkey", { keys });
  }

  const pointForScroll = lastPoint || {
    x: Math.floor(screenSize.width / 2),
    y: Math.floor(screenSize.height / 2),
  };

  return (
    <section className="space-y-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" aria-label="Bot 隔离桌面">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">隔离桌面控制台</p>
          <h2 className="mt-1 text-xl font-semibold text-slate-900">{botName || botSlug} 的 Bot 桌面</h2>
          <p className="mt-1 break-all text-sm text-slate-600">这是案卷「{caseId}」中 Bot「{botSlug}」的隔离桌面；屏幕输入仅发送到此 Bot 的受控运行环境。</p>
        </div>
        <span className="w-fit rounded-full border border-indigo-200 bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-900">案卷 + Bot 隔离 · {desktopAvailable ? "在线" : screenshotBusy ? "连接中" : "不可用"}</span>
      </header>

      <nav className="flex flex-wrap gap-2 border-b border-slate-100 pb-3" aria-label="Bot 桌面面板">
        <button type="button" onClick={() => setPanel("desktop")} aria-current={panel === "desktop" ? "page" : undefined} className={`rounded-lg px-3 py-2 text-sm font-semibold ${panel === "desktop" ? "bg-slate-900 text-white" : "border border-slate-200 text-slate-700 hover:bg-slate-50"}`}>图形桌面</button>
        <button type="button" onClick={() => { setComputerOpened(true); setPanel("computer"); }} aria-current={panel === "computer" ? "page" : undefined} className={`rounded-lg px-3 py-2 text-sm font-semibold ${panel === "computer" ? "bg-slate-900 text-white" : "border border-slate-200 text-slate-700 hover:bg-slate-50"}`}>电脑 / 文件 / 终端</button>
      </nav>

      {computerOpened && <div hidden={panel !== "computer"}>
        <BotComputerWorkspace caseId={caseId} botSlug={botSlug} botName={botName} />
      </div>}

      <div hidden={panel !== "desktop"} className="space-y-4">
        <div className="rounded-xl border border-indigo-200 bg-indigo-50 px-3 py-2 text-sm text-indigo-950">
          <strong>这是该 Bot 的隔离桌面。</strong> 浏览器通过公网代理访问网络。人工接管时暂停 Bot 的鼠标、键盘和命令执行。
        </div>

        {desktopError && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-3 text-sm text-rose-900"><p>{desktopError}</p><p className="mt-1 text-xs">若 Bot 电脑尚未启动，可切换到「电脑 / 文件 / 终端」查看隔离环境状态。桌面 API 未可用时，屏幕控制会保持禁用。</p></div>}
        {desktopNotice && <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-900">{desktopNotice}</div>}

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_300px]">
          <section className="min-w-0 space-y-2" aria-label="隔离桌面截图">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="mr-auto font-semibold text-slate-900">桌面画面</h3>
              <select aria-label="桌面画面刷新频率" value={framesPerSecond}
                onChange={(event) => setFramesPerSecond(Number(event.target.value))}
                className="rounded-lg border border-slate-300 px-2 py-2 text-xs">
                <option value={0.2}>每 5 秒</option><option value={1}>1 帧 / 秒</option>
                <option value={2}>2 帧 / 秒</option><option value={4}>4 帧 / 秒</option>
              </select>
              <button type="button" onClick={() => setPaused((value) => !value)} className="rounded-lg border border-slate-300 px-3 py-2 text-xs">
                {paused ? "恢复画面" : "暂停画面"}
              </button>
              <button type="button" disabled={screenshotBusy} onClick={() => void refreshScreenshot()} className="rounded-lg border border-slate-300 px-3 py-2 text-xs">
                {screenshotBusy ? "读取中…" : "刷新一帧"}
              </button>
              <button type="button" disabled={controlBusy || toolBusy || (!desktopAvailable && control !== "human")}
                onClick={() => void toggleControl()} className="rounded-lg bg-slate-900 px-3 py-2 text-xs font-semibold text-white disabled:opacity-40">
                {controlBusy ? "正在切换…" : control === "human" ? "交还 Bot" : "一键人工接管"}
              </button>
            </div>
            <div className="flex min-h-64 items-center justify-center overflow-auto rounded-xl border border-slate-300 bg-slate-950 p-2">
              {screenshotUrl ? <img
                src={screenshotUrl}
                alt={`${botName || botSlug} 在案卷 ${caseId} 的隔离桌面截图`}
                onClick={clickScreen}
                onLoad={(event) => setScreenSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
                className={`h-auto max-h-[70vh] max-w-full w-auto select-none object-contain ${toolBusy ? "cursor-wait" : canControl ? "cursor-crosshair" : "cursor-default"}`}
                draggable={false}
                title="单击截图位置以发送 CUA click"
              /> : <div className="max-w-lg px-4 py-10 text-center text-sm text-slate-300">
                {screenshotBusy ? "正在读取该 Bot 隔离桌面的 PNG 截图…" : desktopError ? "桌面暂不可用。请检查服务端桌面驱动和权限。" : "等待隔离桌面截图…"}
              </div>}
            </div>
            <p className="break-all text-xs text-slate-500">画面：{screenSize.width && screenSize.height ? `${screenSize.width} × ${screenSize.height} 原始像素` : "尚未读取"}{lastPoint ? ` · 最近点击 (${lastPoint.x}, ${lastPoint.y})` : ""}</p>
          </section>

          <section className="space-y-3" aria-label="CUA 输入控制">
            <div><h3 className="font-semibold text-slate-900">CUA 控制</h3><p className="mt-1 text-xs leading-relaxed text-slate-500">每项操作都会发送到当前案卷和 Bot 的桌面 API，并由服务端进行权限校验。</p></div>
            <form onSubmit={submitTypeText} className="space-y-2 rounded-xl border border-slate-200 p-3">
              <label className="block text-sm font-semibold">输入文本<textarea value={typeText} onChange={(event) => setTypeText(event.target.value)} rows={3} maxLength={4000} placeholder="在 Bot 桌面输入…" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" /></label>
              <button disabled={toolBusy || !canControl || !typeText.trim()} className="w-full rounded-lg bg-blue-700 px-3 py-2 text-sm font-semibold text-white disabled:opacity-40">发送 type_text</button>
            </form>

            <div className="space-y-2 rounded-xl border border-slate-200 p-3">
              <label className="block text-sm font-semibold">按键<select value={key} onChange={(event) => setKey(event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm">{["Return", "Escape", "Tab", "BackSpace", "Delete", "space", "Home", "End", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].map((item) => <option key={item}>{item}</option>)}</select></label>
              <button type="button" disabled={toolBusy || !canControl} onClick={() => void callTool("press_key", { key })} className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold disabled:opacity-40">发送 press_key</button>
            </div>

            <form onSubmit={submitHotkey} className="space-y-2 rounded-xl border border-slate-200 p-3">
              <label className="block text-sm font-semibold">快捷键组合<input value={hotkey} onChange={(event) => setHotkey(event.target.value)} maxLength={80} placeholder="Control_L+C" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm" /></label>
              <button disabled={toolBusy || !canControl} className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold disabled:opacity-40">发送 hotkey</button>
            </form>

            <div className="space-y-2 rounded-xl border border-slate-200 p-3">
              <label className="block text-sm font-semibold">滚动<select value={scrollDirection} onChange={(event) => setScrollDirection(event.target.value as typeof scrollDirection)} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"><option value="up">向上</option><option value="down">向下</option><option value="left">向左</option><option value="right">向右</option></select></label>
              <label className="block text-sm font-medium">像素<input type="number" min={1} max={2000} value={scrollPixels} onChange={(event) => setScrollPixels(Math.max(1, Math.min(2000, Number(event.target.value) || 1)))} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" /></label>
              <button type="button" disabled={toolBusy || !canControl} onClick={() => void callTool("scroll", { x: pointForScroll.x, y: pointForScroll.y, direction: scrollDirection, pixels: scrollPixels })} className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold disabled:opacity-40">在当前点击位置滚动</button>
            </div>

            <p className="rounded-lg bg-slate-50 p-2 text-xs leading-relaxed text-slate-600">滚动以最近一次屏幕点击处为中心；尚未点击时使用屏幕中心 {screenSize.width && screenSize.height ? `(${pointForScroll.x}, ${pointForScroll.y})` : "（截图加载后确定）"}。</p>
          </section>
        </div>
      </div>
    </section>
  );
}
