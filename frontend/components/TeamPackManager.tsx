"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { applyTeamPack, exportTeamPack, listTeamPacks, previewTeamPack } from "@/lib/api";
import type {
  TeamPack,
  TeamPackApplyReport,
  TeamPackPreview,
} from "@/lib/types";

type Props = {
  caseId: string;
  caseTitle: string;
  practiceArea: string;
  onClose: () => void;
  onImported?: () => void;
};

type Stage = "browse" | "review" | "paste" | "done";

// A case type maps onto exactly one practice area. The case row stores the
// subtype (e.g. wage_arrears), while packs declare the area slug.
const CASE_TYPE_TO_AREA: Record<string, string> = {
  wage_arrears: "labor_dispute",
  illegal_dismissal: "labor_dispute",
  overtime_no_contract: "labor_dispute",
  general_labor: "labor_dispute",
  contract_review: "contract_review",
  corporate: "corporate",
  intellectual_property: "intellectual_property",
  criminal_defense: "criminal_defense",
};

function areaOf(caseType: string): string {
  return CASE_TYPE_TO_AREA[caseType] || "labor_dispute";
}

export function TeamPackManager({
  caseId,
  caseTitle,
  practiceArea,
  onClose,
  onImported,
}: Props) {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const onImportedRef = useRef(onImported);
  onImportedRef.current = onImported;

  const [stage, setStage] = useState<Stage>("browse");
  const [packs, setPacks] = useState<TeamPack[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [preview, setPreview] = useState<TeamPackPreview | null>(null);
  const [previewSource, setPreviewSource] = useState("");
  const [pasted, setPasted] = useState("");
  const [report, setReport] = useState<TeamPackApplyReport | null>(null);

  const [exportName, setExportName] = useState("");
  const [exportSlug, setExportSlug] = useState("");
  const [exported, setExported] = useState("");

  useEffect(() => {
    let active = true;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    void listTeamPacks()
      .then((rows) => {
        if (active) setPacks(rows);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "无法加载团队模板");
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

  const openBuiltin = useCallback(async (slug: string) => {
    setBusy(true);
    setError("");
    try {
      const response = await fetch(
        `${process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8000"}/api/team-packs/${slug}`,
      );
      if (!response.ok) throw new Error("无法读取模板内容");
      const data = (await response.json()) as { pack: TeamPack & { document?: string } };
      const document = data.pack.document;
      if (!document) throw new Error("这个模板没有可导入的原始文档");
      // Preview the exact document that would be imported, not a summary.
      const result = await previewTeamPack(document);
      setPreview(result);
      setPreviewSource(document);
      setStage("review");
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "无法预览这个模板");
    } finally {
      setBusy(false);
    }
  }, []);

  const openPasted = useCallback(async () => {
    if (!pasted.trim()) {
      setError("请先粘贴团队模板内容");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const result = await previewTeamPack(pasted);
      setPreview(result);
      setPreviewSource(pasted);
      setStage("review");
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "模板无法通过校验");
    } finally {
      setBusy(false);
    }
  }, [pasted]);

  const confirmImport = useCallback(async () => {
    if (!previewSource) return;
    setBusy(true);
    setError("");
    try {
      const result = await applyTeamPack(caseId, previewSource);
      setReport(result);
      setStage("done");
      onImportedRef.current?.();
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "导入失败");
    } finally {
      setBusy(false);
    }
  }, [caseId, previewSource]);

  const runExport = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      setExported(await exportTeamPack(caseId, exportName, exportSlug));
    } catch (reason: unknown) {
      setError(reason instanceof Error ? reason.message : "导出失败");
    } finally {
      setBusy(false);
    }
  }, [caseId, exportName, exportSlug]);

  const matching = packs.filter((pack) => pack.practice_area === areaOf(practiceArea));
  const others = packs.filter((pack) => pack.practice_area !== areaOf(practiceArea));

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3">
          <div>
            <h2 className="text-base font-semibold text-slate-900">团队模板</h2>
            <p className="text-xs text-slate-500">
              一个文件导入整支团队：Bot、群聊、快捷技能与巡检。当前案卷：{caseTitle}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded px-2 py-1 text-sm text-slate-500 hover:bg-slate-100"
          >
            关闭
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {error ? (
            <div className="mb-3 rounded border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              {error}
            </div>
          ) : null}

          {stage === "browse" ? (
            <div className="space-y-4">
              <div className="rounded border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600">
                模板只携带团队结构，<strong>不会</strong>携带密钥、对话记录、记忆、审批、
                电脑访问或模型设置。导入后 Bot 不会自动开工，巡检保持暂停。
              </div>

              {loading ? (
                <p className="text-sm text-slate-500">正在加载模板…</p>
              ) : (
                <>
                  <section>
                    <h3 className="mb-2 text-sm font-medium text-slate-800">
                      适用于本案领域
                    </h3>
                    {matching.length === 0 ? (
                      <p className="text-sm text-slate-500">
                        没有适用于本案业务领域的内置模板。可以粘贴自定义模板。
                      </p>
                    ) : (
                      <div className="space-y-2">
                        {matching.map((pack) => (
                          <PackCard
                            key={pack.slug}
                            pack={pack}
                            disabled={busy}
                            onSelect={() => void openBuiltin(pack.slug)}
                          />
                        ))}
                      </div>
                    )}
                  </section>

                  {others.length > 0 ? (
                    <section>
                      <h3 className="mb-2 text-sm font-medium text-slate-800">
                        其他领域（需先按该领域新建案件）
                      </h3>
                      <div className="space-y-2 opacity-70">
                        {others.map((pack) => (
                          <PackCard key={pack.slug} pack={pack} disabled onSelect={() => {}} />
                        ))}
                      </div>
                    </section>
                  ) : null}

                  <div className="flex flex-wrap gap-2 border-t border-slate-200 pt-3">
                    <button
                      type="button"
                      onClick={() => setStage("paste")}
                      className="rounded border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
                    >
                      粘贴自定义模板
                    </button>
                  </div>

                  <div className="rounded border border-slate-200 p-3">
                    <h3 className="mb-2 text-sm font-medium text-slate-800">
                      把本案团队导出为模板
                    </h3>
                    <div className="flex flex-wrap gap-2">
                      <input
                        value={exportName}
                        onChange={(event) => setExportName(event.target.value)}
                        placeholder="模板名称"
                        className="flex-1 rounded border border-slate-300 px-2 py-1 text-sm"
                      />
                      <input
                        value={exportSlug}
                        onChange={(event) => setExportSlug(event.target.value)}
                        placeholder="slug（小写字母与短横线）"
                        className="flex-1 rounded border border-slate-300 px-2 py-1 text-sm"
                      />
                      <button
                        type="button"
                        disabled={busy || !exportName.trim() || !exportSlug.trim()}
                        onClick={() => void runExport()}
                        className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white disabled:opacity-40"
                      >
                        导出
                      </button>
                    </div>
                    {exported ? (
                      <textarea
                        readOnly
                        value={exported}
                        rows={8}
                        className="mt-2 w-full rounded border border-slate-300 bg-slate-50 p-2 font-mono text-xs"
                      />
                    ) : null}
                  </div>
                </>
              )}
            </div>
          ) : null}

          {stage === "paste" ? (
            <div className="space-y-3">
              <p className="text-sm text-slate-600">
                粘贴一份 Markdown + YAML frontmatter 团队模板。系统会先校验并展示将创建的内容，
                确认后才会导入。
              </p>
              <textarea
                value={pasted}
                onChange={(event) => setPasted(event.target.value)}
                rows={14}
                placeholder={"---\nversion: 1\nslug: my-team\nname: 我的团队\npractice_area: labor_dispute\nbots:\n  - name: 示例专员\n    role: 角色\n    mandate: 任务授权\n---"}
                className="w-full rounded border border-slate-300 p-2 font-mono text-xs"
              />
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setStage("browse")}
                  className="rounded border border-slate-300 px-3 py-1.5 text-sm"
                >
                  返回
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void openPasted()}
                  className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white disabled:opacity-40"
                >
                  校验并预览
                </button>
              </div>
            </div>
          ) : null}

          {stage === "review" && preview ? (
            <div className="space-y-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-900">{preview.name}</h3>
                <p className="text-xs text-slate-500">
                  领域：{preview.practice_area_name} · 模板来源：{preview.source}
                </p>
              </div>

              {!preview.area_has_knowledge_base ? (
                <div className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  <strong>该领域尚未接入已核验的法规知识库。</strong>
                  {preview.coverage_notice}
                </div>
              ) : null}

              {preview.warnings.map((warning) => (
                <div
                  key={warning}
                  className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800"
                >
                  {warning}
                </div>
              ))}

              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                <Stat label="Bot" value={preview.would_create.bots} />
                <Stat label="群聊" value={preview.would_create.groups} />
                <Stat label="快捷技能" value={preview.would_create.skills} />
                <Stat label="巡检" value={preview.would_create.routines} />
              </div>

              {preview.bots.length > 0 ? (
                <section>
                  <h4 className="mb-1 text-xs font-medium text-slate-700">将加入的 Bot</h4>
                  <ul className="space-y-1">
                    {preview.bots.map((bot) => (
                      <li key={bot.name} className="rounded border border-slate-200 px-2 py-1.5">
                        <div className="text-sm text-slate-900">{bot.name}</div>
                        <div className="text-xs text-slate-500">{bot.role}</div>
                        {bot.tools.length > 0 ? (
                          <div className="mt-1 text-[11px] text-slate-400">
                            工具：{bot.tools.join("、")}
                          </div>
                        ) : (
                          <div className="mt-1 text-[11px] text-slate-400">无工具权限</div>
                        )}
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {preview.groups.length > 0 ? (
                <section>
                  <h4 className="mb-1 text-xs font-medium text-slate-700">将建立的群聊</h4>
                  <ul className="space-y-1">
                    {preview.groups.map((group) => (
                      <li key={group.name} className="rounded border border-slate-200 px-2 py-1.5">
                        <div className="text-sm text-slate-900">{group.name}</div>
                        <div className="text-xs text-slate-500">
                          成员：{group.members.join("、")} · 模式：{group.reply_mode}
                        </div>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              <div className="rounded border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600">
                <div>安全边界：</div>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  <li>不携带密钥、对话记录、记忆或审批</li>
                  <li>不授予电脑访问或连接器权限</li>
                  <li>巡检导入后保持暂停，需你手动启用</li>
                  <li>工具权限只限可委派范围，最终以执行层校验为准</li>
                  <li>所有法律文书仍需执业律师复核</li>
                </ul>
              </div>

              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setStage("browse")}
                  className="rounded border border-slate-300 px-3 py-1.5 text-sm"
                >
                  返回
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void confirmImport()}
                  className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white disabled:opacity-40"
                >
                  {busy ? "正在导入…" : "确认导入到本案"}
                </button>
              </div>
            </div>
          ) : null}

          {stage === "done" && report ? (
            <div className="space-y-3">
              <div className="rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-900">
                已导入「{report.pack.name}」。
              </div>

              {report.warnings.map((warning) => (
                <div
                  key={warning}
                  className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800"
                >
                  {warning}
                </div>
              ))}

              <ResultList
                title="Bot"
                rows={report.bots.map((item) => ({
                  key: item.name,
                  label: item.name,
                  ok: item.ok,
                  note: item.reason,
                }))}
              />
              <ResultList
                title="群聊"
                rows={report.groups.map((item) => ({
                  key: item.name,
                  label: item.name,
                  ok: item.ok,
                  note: item.reason,
                }))}
              />
              <ResultList
                title="快捷技能"
                rows={report.skills.map((item) => ({
                  key: item.slug,
                  label: item.slug,
                  ok: item.ok,
                  note: item.reason,
                }))}
              />
              <ResultList
                title="巡检（已暂停）"
                rows={report.routines.map((item) => ({
                  key: `${item.kind}-${item.title}`,
                  label: item.title || item.kind,
                  ok: item.ok,
                  note: item.reason,
                }))}
              />

              <p className="text-xs text-slate-500">
                Bot 已进入本案编制但不会自动开工，需要你或 Efango 派发任务。
                巡检需要在巡检面板中手动启用。
              </p>

              <button
                type="button"
                onClick={onClose}
                className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white"
              >
                完成
              </button>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function PackCard({
  pack,
  disabled,
  onSelect,
}: {
  pack: TeamPack;
  disabled: boolean;
  onSelect: () => void;
}) {
  return (
    <div className="rounded border border-slate-200 p-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-sm font-medium text-slate-900">{pack.name}</div>
          <div className="text-xs text-slate-500">{pack.practice_area_name}</div>
        </div>
        <button
          type="button"
          disabled={disabled}
          onClick={onSelect}
          className="shrink-0 rounded bg-slate-800 px-3 py-1 text-xs text-white disabled:opacity-40"
        >
          预览并导入
        </button>
      </div>
      <p className="mt-1 text-xs text-slate-600">{pack.description}</p>
      <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-slate-500">
        <span>{pack.bots.length} 名 Bot</span>
        <span>·</span>
        <span>{pack.groups.length} 个群聊</span>
        <span>·</span>
        <span>{pack.skills.length} 个技能</span>
        <span>·</span>
        <span>{pack.routines.length} 个巡检</span>
      </div>
      {pack.coverage_status !== "verified" ? (
        <div className="mt-2 rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-800">
          该领域尚未接入已核验法规库，Bot 不会引用法条
        </div>
      ) : null}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded border border-slate-200 px-2 py-2 text-center">
      <div className="text-lg font-semibold text-slate-900">{value}</div>
      <div className="text-[11px] text-slate-500">{label}</div>
    </div>
  );
}

function ResultList({
  title,
  rows,
}: {
  title: string;
  rows: { key: string; label: string; ok: boolean; note?: string }[];
}) {
  if (rows.length === 0) return null;
  return (
    <section>
      <h4 className="mb-1 text-xs font-medium text-slate-700">{title}</h4>
      <ul className="space-y-1">
        {rows.map((row) => (
          <li
            key={row.key}
            className="flex items-center justify-between rounded border border-slate-200 px-2 py-1 text-xs"
          >
            <span className="text-slate-800">{row.label}</span>
            <span className={row.ok ? "text-emerald-700" : "text-amber-700"}>
              {row.ok ? "已创建" : row.note || "未创建"}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
