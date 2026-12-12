"use client";

import { useCallback, useEffect, useState } from "react";
import {
  deleteNotificationTarget,
  listNotificationDeliveries,
  listNotificationTargets,
  retryNotificationDelivery,
  saveNotificationTarget,
  testNotificationTarget,
} from "@/lib/api";
import type {
  NotificationDelivery,
  NotificationProvider,
  NotificationTarget,
  NotificationTargetWrite,
} from "@/lib/types";

const PROVIDERS: { key: NotificationProvider; label: string; hint: string }[] = [
  { key: "webhook", label: "Webhook", hint: "向自建 HTTPS 地址 POST 一条 JSON 提醒。" },
  { key: "bark", label: "Bark", hint: "iOS 推送，需要 Bark 地址与可选设备密钥。" },
  { key: "ntfy", label: "ntfy", hint: "订阅式推送，向主题地址 POST 文本。" },
  { key: "smtp", label: "邮件（SMTP）", hint: "仅支持 465（TLS）或 587（STARTTLS）。" },
];

const EMPTY_FORM: NotificationTargetWrite = {
  enabled: false,
  url: "",
  smtp_host: "",
  smtp_port: 587,
  sender: "",
  recipient: "",
  username: "",
  token: "",
};

function timeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function statusLabel(status: string): string {
  if (status === "delivered") return "已送达";
  if (status === "failed") return "发送失败";
  if (status === "sending") return "发送中";
  return status;
}

function statusClass(status: string): string {
  if (status === "delivered") return "bg-emerald-50 text-emerald-700 border-emerald-200";
  if (status === "failed") return "bg-red-50 text-red-700 border-red-200";
  return "bg-slate-50 text-slate-600 border-slate-200";
}

/** Owner-level notification targets, real delivery probes and retry controls. */
export function NotificationSettingsPanel() {
  const [targets, setTargets] = useState<NotificationTarget[]>([]);
  const [maxAttempts, setMaxAttempts] = useState(5);
  const [deliveries, setDeliveries] = useState<NotificationDelivery[]>([]);
  const [provider, setProvider] = useState<NotificationProvider>("webhook");
  const [form, setForm] = useState<NotificationTargetWrite>(EMPTY_FORM);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [targetResponse, deliveryRows] = await Promise.all([
        listNotificationTargets(),
        listNotificationDeliveries(50),
      ]);
      setTargets(targetResponse.targets);
      setMaxAttempts(targetResponse.max_attempts);
      setDeliveries(deliveryRows);
      setError("");
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "无法读取通知设置");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const currentTarget = targets.find((item) => item.provider === provider);
  const isSmtp = provider === "smtp";

  const update = <K extends keyof NotificationTargetWrite>(
    key: K,
    value: NotificationTargetWrite[K],
  ) => {
    setForm((previous: NotificationTargetWrite) => ({ ...previous, [key]: value }));
  };

  const handleSave = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await saveNotificationTarget(provider, { ...form, enabled: true });
      setForm(previous => ({ ...previous, token: "" }));
      setNotice("已保存并启用。配置以加密形式存储，界面不会回显密钥。");
      await refresh();
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "保存失败");
    } finally {
      setBusy(false);
    }
  };

  const handleTest = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await testNotificationTarget(provider);
      if (result.ok) {
        setNotice("接收服务已接受测试通知，请到接收端确认。");
      } else {
        setError(`测试发送失败：${result.error ?? "未知错误"}`);
      }
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "测试发送失败");
    } finally {
      setBusy(false);
    }
  };

  const handleDisable = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await deleteNotificationTarget(provider);
      setNotice("已停用并清除这个通知方式。");
      setForm(EMPTY_FORM);
      await refresh();
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "停用失败");
    } finally {
      setBusy(false);
    }
  };

  const handleRetry = async (deliveryId: string) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await retryNotificationDelivery(deliveryId);
      if (result.retried) {
        setNotice(
          result.status === "delivered"
            ? "重试成功，已送达。"
            : `重试后仍失败：${result.reason ?? "未知错误"}`,
        );
      } else {
        setNotice(result.reason ?? "这条记录无需重试。");
      }
      await refresh();
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "重试失败");
    } finally {
      setBusy(false);
    }
  };

  const failedCount = deliveries.filter((row) => row.status === "failed").length;

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
        <h2 className="text-base font-semibold text-[#1f3a5f]">外部通知</h2>
        <p className="mt-2 text-xs leading-relaxed text-slate-600">
          提醒默认只出现在工作台内。配置外部通道后，期间提醒和待办会同步推送出去。
          地址与凭据以加密形式保存，界面不回显；发送失败会记录脱敏后的错误原因，可手动重试，
          最多 {maxAttempts} 次。
        </p>

        <div className="mt-4 flex flex-wrap gap-2">
          {PROVIDERS.map((item) => {
            const target = targets.find((row) => row.provider === item.key);
            const active = item.key === provider;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => {
                  setProvider(item.key);
                  setForm(EMPTY_FORM);
                  setError("");
                  setNotice("");
                }}
                className={`rounded-md border px-3 py-1.5 text-xs ${
                  active
                    ? "border-[#1f3a5f] bg-[#1f3a5f] text-white"
                    : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                {item.label}
                {target?.enabled ? " · 已启用" : ""}
              </button>
            );
          })}
        </div>

        <p className="mt-3 text-xs text-slate-500">
          {PROVIDERS.find((item) => item.key === provider)?.hint}
          {currentTarget?.enabled ? " 当前状态：已启用。" : " 当前状态：未配置。"}
        </p>

        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          {isSmtp ? (
            <>
              <label className="block text-xs text-slate-600">
                SMTP 主机
                <input
                  type="text"
                  value={form.smtp_host}
                  onChange={(event) => update("smtp_host", event.target.value)}
                  placeholder="smtp.example.com"
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
              <label className="block text-xs text-slate-600">
                端口
                <select
                  value={form.smtp_port}
                  onChange={(event) => update("smtp_port", Number(event.target.value) as 465 | 587)}
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                >
                  <option value={587}>587（STARTTLS）</option>
                  <option value={465}>465（TLS）</option>
                </select>
              </label>
              <label className="block text-xs text-slate-600">
                发件人
                <input
                  type="email"
                  value={form.sender}
                  onChange={(event) => update("sender", event.target.value)}
                  placeholder="notifier@example.com"
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
              <label className="block text-xs text-slate-600">
                收件人
                <input
                  type="email"
                  value={form.recipient}
                  onChange={(event) => update("recipient", event.target.value)}
                  placeholder="you@example.com"
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
              <label className="block text-xs text-slate-600">
                登录用户名（可选）
                <input
                  type="text"
                  value={form.username}
                  onChange={(event) => update("username", event.target.value)}
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
              <label className="block text-xs text-slate-600">
                登录密码 / 授权码
                <input
                  type="password"
                  value={form.token}
                  onChange={(event) => update("token", event.target.value)}
                  placeholder="保存后不再显示"
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
            </>
          ) : (
            <>
              <label className="block text-xs text-slate-600 sm:col-span-2">
                通知地址（必须 HTTPS，账号密码请填在下方凭据栏）
                <input
                  type="url"
                  value={form.url}
                  onChange={(event) => update("url", event.target.value)}
                  placeholder="https://example.com/hook"
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
              <label className="block text-xs text-slate-600 sm:col-span-2">
                凭据（Token / 设备密钥，可选）
                <input
                  type="password"
                  value={form.token}
                  onChange={(event) => update("token", event.target.value)}
                  placeholder="保存后不再显示"
                  className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5 text-xs"
                />
              </label>
            </>
          )}
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleSave()}
            className="rounded-md bg-navy px-4 py-2 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
          >
            保存并启用
          </button>
          <button
            type="button"
            disabled={busy || !currentTarget?.enabled}
            onClick={() => void handleTest()}
            className="rounded-md border border-slate-300 px-4 py-2 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            发送测试通知
          </button>
          <button
            type="button"
            disabled={busy || !currentTarget}
            onClick={() => void handleDisable()}
            className="rounded-md border border-red-200 px-4 py-2 text-xs text-red-600 hover:bg-red-50 disabled:opacity-50"
          >
            停用并清除
          </button>
        </div>

        {error ? <p className="mt-3 text-xs text-red-600">{error}</p> : null}
        {notice ? <p className="mt-3 text-xs text-emerald-700">{notice}</p> : null}
      </div>

      <div className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-[#1f3a5f]">投递记录</h3>
          <span className="text-xs text-slate-500">
            共 {deliveries.length} 条{failedCount ? `，失败 ${failedCount} 条` : ""}
          </span>
        </div>

        {loading ? (
          <p className="mt-3 text-xs text-slate-500">读取中…</p>
        ) : deliveries.length === 0 ? (
          <p className="mt-3 text-xs text-slate-500">
            还没有投递记录。启用通道并触发一次提醒后，这里会显示送达情况。
          </p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-2 pr-3 font-medium">方式</th>
                  <th className="py-2 pr-3 font-medium">状态</th>
                  <th className="py-2 pr-3 font-medium">尝试</th>
                  <th className="py-2 pr-3 font-medium">时间</th>
                  <th className="py-2 pr-3 font-medium">原因</th>
                  <th className="py-2 font-medium">操作</th>
                </tr>
              </thead>
              <tbody>
                {deliveries.map((row) => (
                  <tr key={row.id} className="border-b border-slate-100 align-top">
                    <td className="py-2 pr-3 text-slate-700">{row.provider}</td>
                    <td className="py-2 pr-3">
                      <span
                        className={`inline-block rounded border px-1.5 py-0.5 ${statusClass(row.status)}`}
                      >
                        {statusLabel(row.status)}
                      </span>
                    </td>
                    <td className="py-2 pr-3 text-slate-600">
                      {row.attempts} / {maxAttempts}
                    </td>
                    <td className="py-2 pr-3 text-slate-600">{timeLabel(row.updated_at)}</td>
                    <td className="py-2 pr-3 text-slate-500">{row.last_error || "—"}</td>
                    <td className="py-2">
                      {row.can_retry ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleRetry(row.id)}
                          className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                        >
                          重试
                        </button>
                      ) : (
                        <span className="text-slate-400">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
