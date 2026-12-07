"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  createBotSkill,
  deleteBotSkill,
  listBotSkills,
  updateBotSkill,
  type BotSkillOption,
} from "@/lib/api";

type SkillForm = {
  slug: string;
  title: string;
  description: string;
  prompt: string;
};

type Props = {
  onClose: () => void;
  onUpdated?: () => void;
};

const EMPTY_FORM: SkillForm = { slug: "", title: "", description: "", prompt: "" };
const SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]{1,39}$/;

export function BotSkillManager({ onClose, onUpdated }: Props) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [skills, setSkills] = useState<BotSkillOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [busySlug, setBusySlug] = useState<string | null>(null);
  const [showDisabled, setShowDisabled] = useState(true);
  const [query, setQuery] = useState("");
  const [editingSlug, setEditingSlug] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<SkillForm>(EMPTY_FORM);
  const [formError, setFormError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async () => {
    setSkills(await listBotSkills(true));
  }, []);

  useEffect(() => {
    let active = true;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    void listBotSkills(true)
      .then((rows) => {
        if (active) setSkills(rows);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "无法加载快捷技能");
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
  }, []);

  const visibleSkills = skills.filter((skill) => {
    if (!showDisabled && !skill.enabled) return false;
    const needle = query.trim().toLowerCase();
    if (!needle) return true;
    return [skill.slug, skill.title, skill.description].some((value) => value.toLowerCase().includes(needle));
  });

  function startCreate() {
    setEditingSlug(null);
    setFormOpen(true);
    setForm(EMPTY_FORM);
    setFormError("");
    setNotice("");
  }

  function startEdit(skill: BotSkillOption) {
    setEditingSlug(skill.slug);
    setFormOpen(true);
    setForm({
      slug: skill.slug,
      title: skill.title,
      description: skill.description || "",
      prompt: skill.prompt,
    });
    setFormError("");
    setNotice("");
  }

  function validateForm(): string | null {
    const slug = form.slug.trim().toLowerCase();
    if (!editingSlug && !SLUG_PATTERN.test(slug)) {
      return "命令需为 2–40 位小写字母、数字、短横线或下划线，并以字母或数字开头。";
    }
    if (!form.title.trim()) return "请填写技能标题。";
    if (form.title.trim().length > 80) return "技能标题不能超过 80 个字符。";
    if (form.description.length > 240) return "技能说明不能超过 240 个字符。";
    if (!form.prompt.trim()) return "请填写给 Bot 的技能提示词。";
    if (form.prompt.length > 4000) return "技能提示词不能超过 4000 个字符。";
    if (!editingSlug && skills.some((skill) => skill.slug.toLowerCase() === slug)) {
      return "这个命令已经存在，请换一个名称。";
    }
    return null;
  }

  async function saveSkill(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const validation = validateForm();
    if (validation) {
      setFormError(validation);
      return;
    }
    setSaving(true);
    setError("");
    setFormError("");
    setNotice("");
    const payload = {
      title: form.title.trim(),
      description: form.description.trim(),
      prompt: form.prompt.trim(),
    };
    try {
      if (editingSlug) {
        await updateBotSkill(editingSlug, payload);
        setNotice("技能已保存。");
      } else {
        await createBotSkill({ slug: form.slug.trim().toLowerCase(), ...payload });
        setNotice("技能已创建。");
      }
      await refresh();
      onUpdated?.();
      setEditingSlug(null);
      setFormOpen(false);
      setForm(EMPTY_FORM);
    } catch (reason) {
      setFormError(reason instanceof Error ? reason.message : "保存失败，请稍后重试。");
    } finally {
      setSaving(false);
    }
  }

  async function toggleSkill(skill: BotSkillOption) {
    setBusySlug(skill.slug);
    setError("");
    setNotice("");
    try {
      await updateBotSkill(skill.slug, { enabled: !skill.enabled });
      await refresh();
      onUpdated?.();
      setNotice(skill.enabled ? `/${skill.slug} 已停用。` : `/${skill.slug} 已启用。`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "状态更新失败。");
    } finally {
      setBusySlug(null);
    }
  }

  async function removeSkill(skill: BotSkillOption) {
    if (!window.confirm(`移除 /${skill.slug}「${skill.title}」？`)) return;
    setBusySlug(skill.slug);
    setError("");
    setNotice("");
    try {
      await deleteBotSkill(skill.slug);
      await refresh();
      onUpdated?.();
      if (editingSlug === skill.slug) {
        setEditingSlug(null);
        setFormOpen(false);
        setForm(EMPTY_FORM);
      }
      setNotice(`/${skill.slug} 已移除。`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "删除失败。");
    } finally {
      setBusySlug(null);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 overflow-y-auto bg-slate-900/40 p-2 pb-[max(env(safe-area-inset-bottom),0.5rem)] pt-[max(env(safe-area-inset-top),0.5rem)] sm:flex sm:items-center sm:justify-center sm:p-4"
      role="presentation"
    >
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="bot-skill-manager-title"
        className="mx-auto my-2 flex max-h-[calc(100vh-1rem)] w-full max-w-3xl flex-col overflow-hidden rounded-2xl bg-white shadow-2xl sm:my-0 sm:max-h-[90vh]"
      >
        <header className="flex shrink-0 items-start justify-between gap-3 border-b border-slate-100 px-4 py-4 sm:px-5">
          <div className="min-w-0">
            <h2 id="bot-skill-manager-title" className="text-base font-semibold text-slate-900">快捷技能</h2>
            <p className="mt-1 text-xs leading-5 text-slate-500">创建和管理可在聊天中用 / 调用的提示词。技能只补充当前请求，不会授予 Bot 额外工具。</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭快捷技能管理"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-slate-500 hover:bg-slate-100 focus:outline-none focus:ring-2 focus:ring-slate-400"
          >
            <span aria-hidden="true">✕</span>
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-3 sm:px-5 sm:py-4">
          {error && <p className="mb-3 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800" role="alert">{error}</p>}
          {notice && <p className="mb-3 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800" role="status">{notice}</p>}

          <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
            <label className="block min-w-0 flex-1 text-xs text-slate-600">
              <span className="mb-1 block">搜索技能</span>
              <input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="按命令、标题或说明搜索"
                className="min-h-11 w-full rounded-lg border border-slate-300 px-3 text-sm text-slate-800 outline-none focus:border-[#7894b7] focus:ring-2 focus:ring-[#7894b7]/30"
              />
            </label>
            <div className="flex flex-wrap items-center justify-between gap-3 sm:justify-end">
              <label className="inline-flex min-h-11 items-center gap-2 text-xs text-slate-600">
                <input
                  type="checkbox"
                  checked={showDisabled}
                  onChange={(event) => setShowDisabled(event.target.checked)}
                  className="h-4 w-4 rounded border-slate-300 accent-[#172b48]"
                />
                显示停用项
              </label>
              <button
                type="button"
                onClick={startCreate}
                disabled={saving || busySlug !== null}
                className="min-h-11 rounded-lg bg-[#172b48] px-4 text-sm font-semibold text-white hover:bg-[#243f62] disabled:opacity-50"
              >
                新建技能
              </button>
            </div>
          </div>

          {formOpen ? (
            <form onSubmit={(event) => void saveSkill(event)} className="mb-4 rounded-xl border border-[#cbd7e5] bg-[#f8fafc] p-3 sm:p-4">
              <div className="mb-3 flex items-start justify-between gap-3">
                <div>
                  <h3 className="text-sm font-semibold text-slate-900">{editingSlug ? "编辑技能" : "新建技能"}</h3>
                  <p className="mt-1 text-xs leading-5 text-slate-500">聊天中输入 / 命令即可选择；提示词会作为本次请求的一部分发送。</p>
                </div>
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => { setEditingSlug(null); setFormOpen(false); setForm(EMPTY_FORM); setFormError(""); }}
                  className="min-h-11 rounded-lg px-3 text-xs font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-50"
                >
                  取消
                </button>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className="block text-xs text-slate-600">
                  <span className="mb-1 block">命令名称</span>
                  <div className="flex min-h-11 items-center rounded-lg border border-slate-300 bg-white focus-within:border-[#7894b7] focus-within:ring-2 focus-within:ring-[#7894b7]/30">
                    <span className="pl-3 text-sm text-slate-400">/</span>
                    <input
                      required
                      value={form.slug}
                      disabled={!!editingSlug || saving}
                      maxLength={40}
                      onChange={(event) => setForm((current) => ({ ...current, slug: event.target.value.toLowerCase() }))}
                      placeholder="my-skill"
                      aria-label="命令名称，不含斜线"
                      className="min-w-0 flex-1 border-0 bg-transparent px-2 text-sm text-slate-800 outline-none focus:ring-0 disabled:text-slate-500"
                    />
                  </div>
                  <span className="mt-1 block text-[11px] text-slate-400">2–40 位小写字母、数字、短横线或下划线</span>
                </label>
                <label className="block text-xs text-slate-600">
                  <span className="mb-1 block">标题</span>
                  <input
                    required
                    value={form.title}
                    disabled={saving}
                    maxLength={80}
                    onChange={(event) => setForm((current) => ({ ...current, title: event.target.value }))}
                    placeholder="例如：整理证据清单"
                    className="min-h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-800 outline-none focus:border-[#7894b7] focus:ring-2 focus:ring-[#7894b7]/30"
                  />
                </label>
              </div>

              <label className="mt-3 block text-xs text-slate-600">
                <span className="mb-1 block">说明 <span className="text-slate-400">（可选，最多 240 字）</span></span>
                <input
                  value={form.description}
                  disabled={saving}
                  maxLength={240}
                  onChange={(event) => setForm((current) => ({ ...current, description: event.target.value }))}
                  placeholder="说明这个技能适合处理什么任务"
                  className="min-h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-800 outline-none focus:border-[#7894b7] focus:ring-2 focus:ring-[#7894b7]/30"
                />
                <span className="mt-1 block text-right text-[11px] text-slate-400">{form.description.length}/240</span>
              </label>

              <label className="mt-3 block text-xs text-slate-600">
                <span className="mb-1 block">技能提示词 <span className="text-rose-600">必填</span></span>
                <textarea
                  required
                  value={form.prompt}
                  disabled={saving}
                  maxLength={4000}
                  rows={5}
                  onChange={(event) => setForm((current) => ({ ...current, prompt: event.target.value }))}
                  placeholder="写明希望 Bot 如何处理这类请求，以及应遵守的边界。"
                  className="min-h-32 w-full resize-y rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm leading-6 text-slate-800 outline-none focus:border-[#7894b7] focus:ring-2 focus:ring-[#7894b7]/30"
                />
                <span className="mt-1 block text-right text-[11px] text-slate-400">{form.prompt.length}/4000</span>
              </label>

              {formError && <p className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800" role="alert">{formError}</p>}
              <div className="mt-3 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => { setEditingSlug(null); setFormOpen(false); setForm(EMPTY_FORM); setFormError(""); }}
                  className="min-h-11 rounded-lg border border-slate-300 px-4 text-sm font-medium text-slate-700 hover:bg-white disabled:opacity-50"
                >
                  放弃编辑
                </button>
                <button
                  type="submit"
                  disabled={saving}
                  className="min-h-11 rounded-lg bg-[#172b48] px-5 text-sm font-semibold text-white hover:bg-[#243f62] disabled:cursor-wait disabled:opacity-60"
                >
                  {saving ? "正在保存…" : "保存技能"}
                </button>
              </div>
            </form>
          ) : null}

          {loading ? (
            <p className="py-8 text-center text-sm text-slate-500" role="status">正在加载技能…</p>
          ) : visibleSkills.length ? (
            <ul className="space-y-2" aria-label="快捷技能列表">
              {visibleSkills.map((skill) => (
                <li key={skill.slug} className="rounded-xl border border-slate-200 p-3 sm:p-4">
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <code className="rounded-md bg-slate-100 px-2 py-1 text-xs font-semibold text-indigo-700">/{skill.slug}</code>
                        <h3 className="text-sm font-semibold text-slate-900">{skill.title}</h3>
                        <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${skill.enabled ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
                          {skill.enabled ? "启用中" : "已停用"}
                        </span>
                      </div>
                      {skill.description && <p className="mt-2 text-xs leading-5 text-slate-600">{skill.description}</p>}
                      <details className="mt-2">
                        <summary className="min-h-8 cursor-pointer py-1 text-xs font-medium text-slate-500">查看提示词</summary>
                        <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-3 font-sans text-xs leading-5 text-slate-600">{skill.prompt}</pre>
                      </details>
                    </div>
                    <div className="grid grid-cols-2 gap-2 sm:w-40 sm:shrink-0 sm:grid-cols-1">
                      <button
                        type="button"
                        disabled={saving || busySlug !== null}
                        onClick={() => startEdit(skill)}
                        className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        disabled={saving || busySlug !== null}
                        onClick={() => void toggleSkill(skill)}
                        className="min-h-11 rounded-lg border border-slate-300 px-3 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {busySlug === skill.slug ? "处理中…" : skill.enabled ? "停用" : "启用"}
                      </button>
                      <button
                        type="button"
                        disabled={saving || busySlug !== null}
                        onClick={() => void removeSkill(skill)}
                        className="col-span-2 min-h-11 rounded-lg border border-rose-200 px-3 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50 sm:col-span-1"
                      >
                        删除
                      </button>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="rounded-xl border border-dashed border-slate-300 px-4 py-8 text-center text-sm text-slate-500">
              {skills.length === 0 ? "还没有快捷技能。创建一个技能后，可在聊天输入 / 来调用。" : "没有符合条件的技能。"}
            </p>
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
