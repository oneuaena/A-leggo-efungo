"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createPairingChallenge,
  getPairingChallenge,
  getPairingDiagnostics,
  type PairingDiagnostics,
  listPairedDevices,
  revokePairedDevice,
  type PairedDevice,
  type PairingChallenge,
} from "@/lib/workstation-api";

type Props = { caseId: string };

const PAIRING_SCOPE_OPTIONS = [
  ["case:read", "读取案卷状态"],
  ["messages:read", "读取案卷消息"],
  ["messages:write", "从手机发送消息"],
  ["approvals:read", "查看待办与 MCP 审批"],
  ["approvals:write", "提交待办并审批 MCP 写入"],
] as const;

function timeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function safeQrSource(challenge: PairingChallenge): string | null {
  if (challenge.qr_data_url && /^data:image\/(png|jpeg|webp|svg\+xml);/i.test(challenge.qr_data_url)) return challenge.qr_data_url;
  return null;
}

/** Short lived pairing challenge and device revocation controls, scoped to this case. */
export function DevicePairingPanel({ caseId }: Props) {
  const [devices, setDevices] = useState<PairedDevice[]>([]);
  const [challenge, setChallenge] = useState<PairingChallenge | null>(null);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [busyDevice, setBusyDevice] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [diagnostics, setDiagnostics] = useState<PairingDiagnostics | null>(null);
  const [clock, setClock] = useState(Date.now());
  const [selectedScopes, setSelectedScopes] = useState<string[]>(["case:read", "messages:read"]);

  const refreshDevices = useCallback(async (initial = false) => {
    if (initial) setLoading(true);
    try {
      setDevices(await listPairedDevices(caseId));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "已配对设备加载失败");
    } finally {
      if (initial) setLoading(false);
    }
  }, [caseId]);

  useEffect(() => {
    setDevices([]);
    setChallenge(null);
    void refreshDevices(true);
  }, [refreshDevices]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setClock(Date.now());
      void refreshDevices();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [refreshDevices]);

  useEffect(() => {
    if (!challenge || (challenge.status && challenge.status !== "pending")) return;
    let active = true;
    const poll = async () => {
      try {
        const current = await getPairingChallenge(challenge.challenge_id);
        if (!active) return;
        const merged = { ...challenge, ...current };
        setChallenge(merged);
        if (current.status === "claimed") {
          setNotice("移动设备已完成绑定。");
          await refreshDevices();
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : "配对状态同步失败");
      }
    };
    const timer = window.setInterval(() => void poll(), 2500);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [challenge, refreshDevices]);

  const expired = useMemo(() => challenge ? new Date(challenge.expires_at).getTime() <= clock : false, [challenge, clock]);
  const qrSource = challenge ? safeQrSource(challenge) : null;
  const challengeActive = !!challenge && (challenge.status === undefined || challenge.status === "pending") && !expired;

  async function startPairing() {
    if (selectedScopes.length === 0) {
      setError("至少选择一项案卷权限后才能生成配对挑战。");
      return;
    }
    setCreating(true);
    setError("");
    setNotice("");
    try {
      const created = await createPairingChallenge(caseId, selectedScopes);
      setChallenge(created);
      setNotice("一次性配对凭据已生成，请在有效期内用移动端扫描二维码或手动输入 challenge ID 与配对码。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "配对挑战创建失败");
    } finally {
      setCreating(false);
    }
  }

  async function copyPairPayload() {
    if (!challenge) return;
    try {
      await navigator.clipboard.writeText(challenge.qr_payload);
      setNotice("配对链接/载荷已复制。它包含一次性凭据，请仅发给要绑定的手机。");
    } catch {
      setError("无法读取剪贴板权限；请使用二维码或手动输入配对码。");
    }
  }

  async function revoke(device: PairedDevice) {
    if (!window.confirm(`解除设备“${device.label}”的绑定并吊销其会话？`)) return;
    setBusyDevice(device.id);
    setError("");
    try {
      await revokePairedDevice(device.id);
      setNotice(`设备“${device.label}”已解绑，现有会话已请求吊销。`);
      await refreshDevices();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "设备解绑失败");
    } finally {
      setBusyDevice("");
    }
  }

  return (
    <section className="space-y-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6" aria-label="手机配对管理">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div><p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">手机端</p><h2 className="mt-1 text-xl font-semibold text-slate-900">远程设备配对</h2><p className="mt-1 text-sm text-slate-600">配对挑战绑定到当前案卷，短时有效且只能使用一次；已绑定设备可随时吊销。</p></div>
        <button disabled={creating} onClick={() => void startPairing()} className="w-fit rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{creating ? "生成中…" : "生成配对码"}</button>
      </header>

      <details className="space-y-2 rounded-lg border border-slate-200 p-3">
        <summary className="cursor-pointer text-sm font-semibold">远程配对诊断</summary>
        <button type="button" className="rounded border border-slate-300 px-2 py-1 text-xs" onClick={() => {
          void getPairingDiagnostics().then(setDiagnostics).catch((reason) => setError(String(reason.message ?? reason)));
        }}>运行配置检查</button>
        {diagnostics && <>
          <ul className="space-y-1 text-xs">
            {diagnostics.checks.map((check) => <li key={check.key}>{check.ok ? "通过" : "待检查"} · {check.detail}</li>)}
          </ul>
          <p className="text-xs text-slate-500">公网反代连通性待实测。</p>
          {Object.entries(diagnostics.templates).map(([name, template]) =>
            <details key={name}><summary className="cursor-pointer text-xs">{name}</summary>
              <pre className="overflow-auto rounded bg-slate-50 p-2 text-xs">{template}</pre>
            </details>
          )}
        </>}
      </details>

      <fieldset className="space-y-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
        <legend className="px-1 text-sm font-semibold text-slate-800">本次配对授予的权限</legend>
        <p className="text-xs leading-relaxed text-slate-600">仅授予手机实际需要的权限。心跳权限由服务器自动添加，用于在线状态，不开放其他数据访问。</p>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {PAIRING_SCOPE_OPTIONS.map(([scope, label]) => (
            <label key={scope} className="flex items-center gap-2 rounded-lg bg-white px-3 py-2 text-sm text-slate-700">
              <input
                type="checkbox"
                checked={selectedScopes.includes(scope)}
                onChange={(event) => setSelectedScopes((current) => event.target.checked
                  ? [...new Set([...current, scope])]
                  : current.filter((item) => item !== scope))}
              />
              <span>{label}<code className="ml-1 text-[10px] text-slate-500">{scope}</code></span>
            </label>
          ))}
        </div>
        {selectedScopes.length === 0 && <p className="text-xs font-medium text-amber-800">至少选一项权限后才能生成配对挑战。</p>}
      </fieldset>

      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}<button onClick={() => void refreshDevices(true)} className="ml-2 font-semibold underline">重试</button></div>}
      {notice && <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{notice}</div>}

      {challenge && <section className="rounded-xl border border-slate-200 p-4" aria-label="当前配对挑战">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
          {challengeActive && qrSource && <img src={qrSource} alt="一次性移动设备配对二维码" className="h-40 w-40 self-center rounded-lg border border-slate-200 bg-white object-contain p-2 sm:self-auto" />}
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2"><h3 className="font-semibold">配对挑战</h3><span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${challenge.status === "claimed" ? "bg-emerald-100 text-emerald-800" : challengeActive ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-700"}`}>{expired && challengeActive ? "expired" : challenge.status || "pending"}</span></div>
            {challengeActive ? <>
              <p className="mt-3 text-xs text-slate-500">一次性配对码</p><p className="mt-1 break-all font-mono text-2xl font-bold tracking-[0.18em] text-slate-900 sm:text-3xl">{challenge.pairing_code}</p>
              <p className="mt-2 text-sm text-slate-600">有效期至 {timeLabel(challenge.expires_at)}。请勿把此码发送给不受信任的人。</p>
              <p className="mt-1 break-all text-xs text-slate-500">Challenge ID：<code>{challenge.challenge_id}</code></p>
              <p className="mt-1 break-all text-xs text-slate-500">可扫描二维码打开移动端；或者手动输入上方配对码。</p>
              <button onClick={() => void copyPairPayload()} className="mt-2 rounded-lg border border-slate-300 px-3 py-2 text-xs font-semibold">复制配对载荷</button>
              {!qrSource && <p className="mt-2 rounded-lg bg-slate-50 p-2 text-xs text-slate-600">服务器未返回二维码图片；可以在移动端输入上方配对码完成绑定。</p>}
            </> : <p className="mt-2 text-sm text-slate-600">{challenge.status === "claimed" ? "此挑战已被使用。" : `此挑战已${expired ? "过期" : "失效"}，请生成新的配对码。`}</p>}
            <div className="mt-2"><p className="text-xs font-semibold text-slate-600">此挑战将授予</p><div className="mt-1 flex flex-wrap gap-1">{challenge.scopes.map((scope) => <span key={scope} className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-700">{scope}{scope === "device:heartbeat" ? " · 自动" : ""}</span>)}</div></div>
          </div>
        </div>
      </section>}

      <section className="space-y-3" aria-labelledby="paired-device-heading">
        <div className="flex items-center justify-between"><div><h3 id="paired-device-heading" className="font-semibold">已绑定设备</h3><p className="text-xs text-slate-500">在线状态基于设备心跳；列表自动刷新。</p></div><button disabled={loading} onClick={() => void refreshDevices(true)} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-40">刷新</button></div>
        {loading && devices.length === 0 ? <div className="rounded-xl bg-slate-50 p-5 text-sm text-slate-600">正在读取设备状态…</div> : devices.length === 0 ? <div className="rounded-xl border border-dashed border-slate-300 p-5 text-sm text-slate-600">当前案卷还没有已绑定设备。</div> : <ul className="grid grid-cols-1 gap-3 md:grid-cols-2">{devices.map((device) => <li key={device.id} className="min-w-0 rounded-xl border border-slate-200 p-4">
          <div className="flex items-start justify-between gap-3"><div className="min-w-0"><h4 className="truncate font-semibold text-slate-900">{device.label}</h4><p className="mt-1 text-sm text-slate-600">{device.case_ids.length} 个案卷 · {device.scopes.length} 项权限</p></div><span className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-semibold ${device.revoked_at ? "bg-slate-200 text-slate-600" : device.online ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-800"}`}>{device.revoked_at ? "revoked" : device.online ? "online" : "offline"}</span></div>
          <p className="mt-3 text-xs text-slate-500">最后心跳：{timeLabel(device.last_seen_at)}</p><p className="text-xs text-slate-500">凭据到期：{timeLabel(device.token_expires_at)}</p>
          <div className="mt-2 flex flex-wrap gap-1">{device.scopes.map((scope) => <span key={scope} className="rounded bg-slate-100 px-2 py-1 text-xs text-slate-600">{scope}</span>)}</div>
          {!device.revoked_at && <button disabled={!!busyDevice} onClick={() => void revoke(device)} className="mt-3 rounded-lg border border-rose-300 px-3 py-2 text-sm font-semibold text-rose-700 disabled:opacity-40">{busyDevice === device.id ? "解绑中…" : "解绑并吊销会话"}</button>}
        </li>)}</ul>}
      </section>
    </section>
  );
}
