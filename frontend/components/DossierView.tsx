"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  archiveCase,
  deleteCase,
  deleteEvidence,
  deliverablesExportUrl,
  fetchEvidenceDetail,
  evidenceOriginalUrl,
  getLawyerReview,
  startCaseAnalysis,
  submitLawyerReview,
  uploadEvidenceBatch,
  uploadTextEvidence,
} from "@/lib/api";
import {
  FACT_LABEL,
  type CaseAnalytics,
  type CaseDetail,
  type DeliverablesResponse,
  type EvidenceDetail,
  type EvidenceRole,
  type LawyerReviewOutcome,
  type LawyerReviewRecord,
} from "@/lib/types";
import { MarkdownDoc } from "./MarkdownDoc";
import { ArtifactWorkspace } from "./ArtifactWorkspace";
import { CaseDraftPanel } from "./CaseDraftPanel";
import { LitigationPanel } from "./LitigationPanel";
import { CasePracticePanel } from "./CasePracticePanel";

type DeliverableDocTab = "plan" | "application" | "evidence_schedule";

export function DossierView({
  detail,
  analytics,
  deliverables,
  focusEvidenceId,
  onClearFocusEvidence,
  onRefresh,
  onCaseDeleted,
  guard,
}: {
  detail: CaseDetail;
  analytics: CaseAnalytics | null;
  deliverables: DeliverablesResponse | null;
  focusEvidenceId?: string | null;
  onClearFocusEvidence?: () => void;
  onRefresh: () => Promise<void>;
  onCaseDeleted: () => void | Promise<void>;
  guard: (work: () => Promise<void>) => Promise<void>;
}) {
  const [selectedEvidenceId, setSelectedEvidenceId] = useState<string | null>(focusEvidenceId ?? null);
  const [selectedFactId, setSelectedFactId] = useState<string | null>(null);
  const [previewDoc, setPreviewDoc] = useState<EvidenceDetail | null>(null);
  const [deferIntake, setDeferIntake] = useState(false);
  const [documentRole, setDocumentRole] = useState<EvidenceRole>("own_material");
  const [dragActive, setDragActive] = useState(false);
  const [evidenceUploadError, setEvidenceUploadError] = useState("");
  const [supportsDirectoryPicker, setSupportsDirectoryPicker] = useState(false);

  // Paste text form state
  const [showTextForm, setShowTextForm] = useState(false);
  const [textTitle, setTextTitle] = useState("补充说明.md");
  const [textContent, setTextContent] = useState("");
  const [autoStartText, setAutoStartText] = useState(detail.status !== "intake");

  // Deliverable tab & copy state
  const [docTab, setDocTab] = useState<DeliverableDocTab>("plan");
  const [copiedDoc, setCopiedDoc] = useState(false);
  const [artifactWorkspaceOpen, setArtifactWorkspaceOpen] = useState(false);
  const [lawyerReview, setLawyerReview] = useState<LawyerReviewRecord | null>(null);
  const [lawyerReviewLoading, setLawyerReviewLoading] = useState(false);
  const [lawyerReviewSaving, setLawyerReviewSaving] = useState(false);
  const [lawyerReviewError, setLawyerReviewError] = useState<string | null>(null);
  const [reviewerName, setReviewerName] = useState("");
  const [reviewerLicense, setReviewerLicense] = useState("");
  const [reviewOutcome, setReviewOutcome] = useState<LawyerReviewOutcome | "">("");
  const [reviewNotes, setReviewNotes] = useState("");
  const evidenceSectionRef = useRef<HTMLElement | null>(null);
  const deliverablesSectionRef = useRef<HTMLElement | null>(null);
  const directoryInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    const input = directoryInputRef.current;
    if (!input) return;
    input.setAttribute("webkitdirectory", "");
    setSupportsDirectoryPicker("webkitdirectory" in input);
  }, []);

  // Interactive compensation calculator
  const [showCalc, setShowCalc] = useState(false);
  const [calcWage, setCalcWage] = useState(8000);
  const [calcN, setCalcN] = useState(1);
  const [calcUnpaidMonths, setCalcUnpaidMonths] = useState(0);
  const [calcNoContractMonths, setCalcNoContractMonths] = useState(0);
  const [calcRestDays, setCalcRestDays] = useState(0);
  const [calcWeekdayHours, setCalcWeekdayHours] = useState(0);
  const canRecordLawyerReview = detail.deliverables_ready && Boolean(deliverables);

  useEffect(() => {
    if (focusEvidenceId) {
      setSelectedEvidenceId(focusEvidenceId);
      setSelectedFactId(null);
    }
  }, [focusEvidenceId]);

  useEffect(() => {
    if (!canRecordLawyerReview) {
      setLawyerReview(null);
      return;
    }
    let active = true;
    setLawyerReviewLoading(true);
    setLawyerReviewError(null);
    void getLawyerReview(detail.id)
      .then((record) => {
        if (!active) return;
        setLawyerReview(record);
        setReviewerName(record.reviewer_name ?? "");
        setReviewerLicense(record.license_number ?? "");
        setReviewOutcome(record.outcome ?? "");
        setReviewNotes(record.notes ?? "");
      })
      .catch((error: unknown) => {
        if (!active) return;
        setLawyerReviewError(error instanceof Error ? error.message : "读取复核记录失败");
      })
      .finally(() => {
        if (active) setLawyerReviewLoading(false);
      });
    return () => {
      active = false;
    };
  }, [detail.id, canRecordLawyerReview]);

  useEffect(() => {
    if (!analytics?.tenure) return;
    if (analytics.tenure.monthly_wage && analytics.tenure.monthly_wage > 0) {
      setCalcWage(analytics.tenure.monthly_wage);
    }
    if (analytics.tenure.n_multiplier > 0) {
      setCalcN(analytics.tenure.n_multiplier);
    }
    if (detail.case_type === "overtime_no_contract") {
      setCalcNoContractMonths(10);
    }
  }, [analytics, detail.case_type]);

  const canModifyEvidence = !["archived", "deleting"].includes(detail.status);
  const canDeleteEvidence = detail.status === "intake" || detail.status === "waiting_user";

  const selectedFact = detail.facts.find((f) => f.id === selectedFactId) ?? null;

  const isFactHighlighted = (factId: string, evIds: string[]) => {
    if (selectedFactId) return factId === selectedFactId;
    if (selectedEvidenceId) return evIds.includes(selectedEvidenceId);
    return false;
  };

  const isEvidenceHighlighted = (evId: string) => {
    if (selectedEvidenceId) return evId === selectedEvidenceId;
    if (selectedFact) return selectedFact.evidence_ids.includes(evId);
    return false;
  };

  async function handleFiles(fileList: FileList | File[]) {
    const arr = Array.from(fileList);
    if (!arr.length) return;
    if (arr.length > 10) {
      setEvidenceUploadError(`一次最多上传 10 份材料，当前选择了 ${arr.length} 份。请把文件夹拆成较小批次。`);
      return;
    }
    const oversized = arr.find((file) => file.size > 20 * 1024 * 1024);
    if (oversized) {
      setEvidenceUploadError(`文件《${oversized.name}》超过单文件 20MiB 限制。`);
      return;
    }
    const totalBytes = arr.reduce((total, file) => total + file.size, 0);
    if (totalBytes > 40 * 1024 * 1024) {
      setEvidenceUploadError("每批材料合计不能超过 40MiB。请把文件夹拆成较小批次。");
      return;
    }
    setEvidenceUploadError("");
    await guard(async () => {
      await uploadEvidenceBatch(detail.id, arr, detail.status === "intake" ? deferIntake : false, documentRole);
      await onRefresh();
    });
  }

  const daily2175 = calcWage / 21.75;
  const hourly2175 = daily2175 / 8;
  const estUnpaid = Math.round(calcWage * calcUnpaidMonths * 100) / 100;
  const estN = Math.round(calcWage * calcN * 100) / 100;
  const est2N = Math.round(calcWage * calcN * 2 * 100) / 100;
  const estNoContract = Math.round(calcWage * Math.min(11, Math.max(0, calcNoContractMonths)) * 100) / 100;
  const estOvertime =
    Math.round((daily2175 * 2 * calcRestDays + hourly2175 * 1.5 * calcWeekdayHours) * 100) / 100;

  const activeDeliverableText = deliverables
    ? docTab === "plan"
      ? deliverables.plan_markdown
      : docTab === "application"
        ? deliverables.application_markdown
        : deliverables.evidence_schedule_markdown
    : "";

  function requestCaseDeletion() {
    const accepted = window.confirm(
      `永久删除「${detail.title}」及本机保存的案卷、聊天、审计记录和上传原件？此操作无法撤销。`,
    );
    if (!accepted) return;
    void guard(async () => {
      await deleteCase(detail.id);
      await onCaseDeleted();
    });
  }

  async function recordLawyerReview() {
    if (!reviewerName.trim() || !reviewOutcome) {
      setLawyerReviewError("请填写复核人姓名并选择复核结果。 ");
      return;
    }
    setLawyerReviewSaving(true);
    setLawyerReviewError(null);
    try {
      const record = await submitLawyerReview(detail.id, {
        reviewer_name: reviewerName.trim(),
        license_number: reviewerLicense.trim() || undefined,
        outcome: reviewOutcome,
        notes: reviewNotes.trim() || undefined,
      });
      setLawyerReview(record);
      setReviewerName(record.reviewer_name ?? "");
      setReviewerLicense(record.license_number ?? "");
      setReviewOutcome(record.outcome ?? "");
      setReviewNotes(record.notes ?? "");
    } catch (error: unknown) {
      setLawyerReviewError(error instanceof Error ? error.message : "保存复核记录失败");
    } finally {
      setLawyerReviewSaving(false);
    }
  }

  const sol = analytics?.statute_of_limitations;
  const solBadgeClass =
    sol?.status === "expired"
      ? "border-rose-200 bg-rose-50 text-rose-800"
      : sol?.status === "urgent"
        ? "border-amber-200 bg-amber-50 text-amber-800"
        : sol?.status === "safe"
          ? "border-emerald-200 bg-emerald-50 text-emerald-800"
          : "border-slate-200 bg-slate-50 text-slate-700";

  return (
    <div className="space-y-5 text-sm">
      {(detail.status === "intake" || detail.status === "waiting_user" || (detail.deliverables_ready && deliverables)) && (
        <div className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-white/95 px-3 py-2 shadow-sm backdrop-blur">
          <span className="text-xs font-medium text-slate-700">
            {detail.deliverables_ready && deliverables
              ? "AI 独立审查已通过，文书草稿可查看并下载；提交前请由执业律师复核。"
              : detail.status === "waiting_user"
                ? "案卷正在等待补充材料。"
                : "先整理材料，再交给专员团队分析。"}
          </span>
          <div className="flex flex-wrap gap-2">
            {(detail.status === "intake" || detail.status === "waiting_user") && (
              <button
                type="button"
                onClick={() => evidenceSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" })}
                className="min-h-9 rounded-md border border-[#1f3a5f]/30 bg-slate-50 px-3 text-xs font-semibold text-[#1f3a5f]"
              >
                前往补充材料
              </button>
            )}
            {detail.deliverables_ready && deliverables && (
              <button
                type="button"
                onClick={() => deliverablesSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" })}
                className="min-h-9 rounded-md bg-emerald-700 px-3 text-xs font-semibold text-white"
              >
                查看并下载交付件
              </button>
            )}
          </div>
        </div>
      )}
      <section className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50/60 p-3">
        <div>
          <h2 className="text-xs font-semibold text-rose-900">本机隐私管理</h2>
          <p className="mt-0.5 text-xs text-rose-800">删除会清除本案聊天、审计、上传原件和派生记录。</p>
        </div>
        <button
          type="button"
          onClick={requestCaseDeletion}
          className="min-h-9 rounded-md border border-rose-300 bg-white px-3 text-xs font-semibold text-rose-800 hover:bg-rose-100"
        >
          永久删除本案
        </button>
      </section>
      {detail.practice_area === "labor_dispute" && detail.party_role === "plaintiff_applicant" ? (
      <section className="rounded-lg border border-line bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-[#1f3a5f]">案情量化概览与时效体检</h2>
            <p className="text-xs text-slate-500">
              {analytics?.employee || "劳动者[待核验]"} vs {analytics?.employer || "用人单位[待核验]"} · 履约地：
              {analytics?.venue || "[待核验]"}
            </p>
          </div>
          <button
            className="rounded border border-[#1f3a5f]/30 bg-slate-50 px-2.5 py-1 text-xs font-medium text-[#1f3a5f] hover:bg-slate-100"
            onClick={() => setShowCalc((v) => !v)}
          >
            {showCalc ? "收起赔偿测算器" : "打开交互式赔偿测算器"}
          </button>
        </div>

        <div className="mt-3 grid gap-3 md:grid-cols-3">
          <div className={`rounded-md border p-3 ${solBadgeClass}`}>
            <div className="text-[11px] font-medium opacity-80">一年仲裁时效（仲裁法第 27 条）</div>
            <div className="mt-1 text-base font-bold">
              {sol?.days_remaining !== null && sol?.days_remaining !== undefined
                ? sol.days_remaining >= 0
                  ? `距届满约 ${sol.days_remaining} 天`
                  : `参考点已超期 ${Math.abs(sol.days_remaining)} 天`
                : "起算日待核验"}
            </div>
            <div className="mt-1 text-[11px]">
              参考截止：{sol?.deadline || "未提取停止用工日"}
            </div>
          </div>

          <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-slate-800">
            <div className="text-[11px] font-medium text-slate-500">工龄与 N/2N 系数（第 47/87 条参考）</div>
            <div className="mt-1 text-base font-bold text-[#1f3a5f]">
              {analytics?.tenure?.years_display || "待核验"} · N={analytics?.tenure?.n_multiplier || 0}
            </div>
            <div className="mt-1 text-[11px] text-slate-600">
              {analytics?.tenure?.n_amount
                ? `N≈¥${analytics.tenure.n_amount} / 2N≈¥${analytics.tenure.two_n_amount}`
                : "月薪基数待核验"}
            </div>
          </div>

          <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-slate-800">
            <div className="text-[11px] font-medium text-slate-500">证据链与法条核验覆盖</div>
            <div className="mt-1 text-base font-bold text-[#1f3a5f]">
              证据 {analytics?.coverage.parsed_evidence_count ?? detail.evidence.length}/{detail.evidence.length} · 已证实事实{" "}
              {analytics?.coverage.fact_counts.confirmed_fact ?? 0}
            </div>
            <div className="mt-1 text-[11px] text-slate-600">
              已核验法条 {analytics?.coverage.verified_citation_count ?? 0}/{detail.citations.length} · 敞口质疑{" "}
              {analytics?.coverage.open_challenges_count ?? 0}
            </div>
          </div>
        </div>

        {showCalc && (
          <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50/70 p-3">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-semibold text-[#1f3a5f]">
                交互式劳动争议金额参考测算器（按 21.75 天计薪日 · 仅供办案评估 [待核验]）
              </span>
            </div>
            <div className="grid gap-3 sm:grid-cols-3 md:grid-cols-6">
              <label className="text-xs text-slate-600">
                <span>月薪基数 (元)</span>
                <input
                  type="number"
                  min={0}
                  value={calcWage}
                  onChange={(e) => setCalcWage(Math.max(0, Number(e.target.value) || 0))}
                  className="mt-1 w-full rounded border border-line bg-white px-2 py-1 text-xs"
                />
              </label>
              <label className="text-xs text-slate-600">
                <span>法定工龄 N</span>
                <input
                  type="number"
                  step="0.5"
                  min={0}
                  value={calcN}
                  onChange={(e) => setCalcN(Math.max(0, Number(e.target.value) || 0))}
                  className="mt-1 w-full rounded border border-line bg-white px-2 py-1 text-xs"
                />
              </label>
              <label className="text-xs text-slate-600">
                <span>欠薪月数</span>
                <input
                  type="number"
                  step="0.1"
                  min={0}
                  value={calcUnpaidMonths}
                  onChange={(e) => setCalcUnpaidMonths(Math.max(0, Number(e.target.value) || 0))}
                  className="mt-1 w-full rounded border border-line bg-white px-2 py-1 text-xs"
                />
              </label>
              <label className="text-xs text-slate-600">
                <span>未签合同月数 (0-11)</span>
                <input
                  type="number"
                  max={11}
                  min={0}
                  value={calcNoContractMonths}
                  onChange={(e) => setCalcNoContractMonths(Math.max(0, Math.min(11, Number(e.target.value) || 0)))}
                  className="mt-1 w-full rounded border border-line bg-white px-2 py-1 text-xs"
                />
              </label>
              <label className="text-xs text-slate-600">
                <span>休息日加班 (天)</span>
                <input
                  type="number"
                  step="0.5"
                  min={0}
                  value={calcRestDays}
                  onChange={(e) => setCalcRestDays(Math.max(0, Number(e.target.value) || 0))}
                  className="mt-1 w-full rounded border border-line bg-white px-2 py-1 text-xs"
                />
              </label>
              <label className="text-xs text-slate-600">
                <span>工作日延时 (小时)</span>
                <input
                  type="number"
                  step="1"
                  min={0}
                  value={calcWeekdayHours}
                  onChange={(e) => setCalcWeekdayHours(Math.max(0, Number(e.target.value) || 0))}
                  className="mt-1 w-full rounded border border-line bg-white px-2 py-1 text-xs"
                />
              </label>
            </div>
            <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-5">
              <div className="rounded border border-slate-200 bg-white p-2">
                <div className="text-slate-500">欠薪参考金额</div>
                <div className="font-bold text-slate-900">¥ {estUnpaid.toLocaleString()}</div>
              </div>
              <div className="rounded border border-slate-200 bg-white p-2">
                <div className="text-slate-500">经济补偿 (N)</div>
                <div className="font-bold text-slate-900">¥ {estN.toLocaleString()}</div>
              </div>
              <div className="rounded border border-slate-200 bg-white p-2">
                <div className="text-slate-500">违法解除赔偿 (2N)</div>
                <div className="font-bold text-[#1f3a5f]">¥ {est2N.toLocaleString()}</div>
              </div>
              <div className="rounded border border-slate-200 bg-white p-2">
                <div className="text-slate-500">未签合同二倍差额</div>
                <div className="font-bold text-slate-900">¥ {estNoContract.toLocaleString()}</div>
              </div>
              <div className="rounded border border-slate-200 bg-white p-2">
                <div className="text-slate-500">加班费合计 (200%/150%)</div>
                <div className="font-bold text-slate-900">¥ {estOvertime.toLocaleString()}</div>
              </div>
            </div>
          </div>
        )}
      </section>
      ) : (
        <CasePracticePanel key={detail.id} detail={detail} analytics={analytics} onRefresh={onRefresh} guard={guard} />
      )}

      <CaseDraftPanel key={detail.id} detail={detail} onRefresh={onRefresh} guard={guard} />
      <LitigationPanel key={detail.id} detail={detail} revision={detail.updated_at + detail.evidence.length} guard={guard} />

      {/* Evidence upload */}
      <section ref={evidenceSectionRef} className="scroll-mt-3 rounded-lg border border-line bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-semibold text-slate-900">证据材料上传与管理（支持 PDF / Word .docx / Excel .xlsx / CSV / Markdown / 图片）</h2>
            <p className="text-xs text-slate-500">
              当前阶段：{canModifyEvidence ? "可自由补充或整理材料" : "案件已过初筛补件期，仅可只读浏览"}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              className="rounded border border-line px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
              onClick={() => setShowTextForm((v) => !v)}
            >
              {showTextForm ? "收起文本录入" : "在线粘贴文本补充"}
            </button>
            {detail.status === "intake" && detail.evidence.length > 0 && (
              <button
                className="rounded bg-[#1f3a5f] px-3 py-1 text-xs font-medium text-white hover:bg-[#162b47]"
                onClick={() =>
                  void guard(async () => {
                    await startCaseAnalysis(detail.id);
                    await onRefresh();
                  })
                }
              >
                启动团队分析流水线
              </button>
            )}
          </div>
        </div>

        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragActive(false);
            if (e.dataTransfer.files.length) {
              void handleFiles(e.dataTransfer.files);
            }
          }}
          className={`mt-3 rounded-lg border-2 border-dashed p-4 text-center transition-colors ${
            dragActive ? "border-[#1f3a5f] bg-slate-50" : "border-slate-300 bg-slate-50/40"
          }`}
        >
          <p className="text-xs text-slate-600">
            将多份文件拖拽至此处，或{" "}
            <label className="cursor-pointer font-semibold text-[#1f3a5f] underline">
              点击选择多文件批量上传
              <input
                type="file"
                multiple
                accept=".pdf,.docx,.xlsx,.csv,.tsv,.txt,.md,.json,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp,.heic,.heif,.mp3,.wav,.m4a,.aac,.mp4"
                className="hidden"
                onChange={(e) => {
                  if (e.target.files?.length) {
                    void handleFiles(e.target.files);
                    e.target.value = "";
                  }
                }}
              />
            </label>
            {supportsDirectoryPicker && <>
              {" "}·{" "}
              <button type="button" className="font-semibold text-[#1f3a5f] underline" onClick={() => directoryInputRef.current?.click()}>
                从电脑选择文件夹
              </button>
            </>}
          </p>
          <input
            ref={directoryInputRef}
            type="file"
            multiple
            accept=".pdf,.docx,.xlsx,.csv,.tsv,.txt,.md,.json,.png,.jpg,.jpeg,.tif,.tiff,.webp,.bmp,.heic,.heif,.mp3,.wav,.m4a,.aac,.mp4"
            className="hidden"
            onChange={(event) => {
              if (event.target.files?.length) void handleFiles(event.target.files);
              event.currentTarget.value = "";
            }}
          />
          <p className="mt-1 text-[10px] leading-4 text-slate-500">只读取你明确选中的文件；每批最多 10 份、合计 40MiB，不扫描其他目录。</p>
          <label className="mt-2 flex items-center justify-center gap-2 text-xs">
            材料角色
            <select className="rounded border border-line bg-white px-2 py-1" value={documentRole}
              onChange={(event) => setDocumentRole(event.target.value as EvidenceRole)}>
              <option value="own_material">我方 / 一般材料</option><option value="opponent_complaint">对方起诉状</option>
              <option value="opponent_defense">对方答辩状</option><option value="counterclaim">反诉状</option>
              <option value="counter_evidence">对方反证</option><option value="first_instance_judgment">一审判决书</option>
            </select>
          </label>
          {evidenceUploadError && <p className="mt-2 rounded border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-left text-[11px] text-rose-800" role="alert">{evidenceUploadError}</p>}
          {detail.status === "intake" && (
            <label className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-slate-500">
              <input
                type="checkbox"
                checked={deferIntake}
                onChange={(e) => setDeferIntake(e.target.checked)}
              />
              先批量攒齐材料，暂不自动触发团队建档（稍后点上方“启动团队分析流水线”）
            </label>
          )}
        </div>

        {showTextForm && (
          <form
            className="mt-3 space-y-2 rounded-md border border-slate-200 bg-slate-50 p-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (!textContent.trim()) return;
              void guard(async () => {
                await uploadTextEvidence(detail.id, textTitle.trim() || "补充说明.md", textContent, autoStartText || documentRole !== "own_material", documentRole);
                setTextContent("");
                setShowTextForm(false);
                await onRefresh();
              });
            }}
          >
            <div className="flex flex-wrap gap-2">
              <input
                className="flex-1 rounded border border-line bg-white px-2 py-1 text-xs"
                value={textTitle}
                onChange={(e) => setTextTitle(e.target.value)}
                placeholder="材料标题（如：2026年8月微信说明.md）"
              />
              {detail.status === "intake" && (
                <label className="flex items-center gap-1 text-xs text-slate-600">
                  <input
                    type="checkbox"
                    checked={autoStartText}
                    onChange={(e) => setAutoStartText(e.target.checked)}
                  />
                  保存后立即启动分析
                </label>
              )}
            </div>
            <textarea
              rows={4}
              className="w-full rounded border border-line bg-white p-2 text-xs"
              value={textContent}
              onChange={(e) => setTextContent(e.target.value)}
              placeholder="在此粘贴聊天记录文字、工资流水明细或补充情况说明..."
            />
            <button className="rounded bg-[#1f3a5f] px-3 py-1 text-xs text-white">保存文本证据</button>
          </form>
        )}

        {(selectedEvidenceId || selectedFactId) && (
          <div className="mt-3 flex items-center justify-between rounded border border-[#1f3a5f]/30 bg-slate-50 px-3 py-1.5 text-xs text-[#1f3a5f]">
            <span>
              {selectedEvidenceId
                ? "已开启双向高亮：右侧事实卡片中标蓝条目引用了当前选中证据"
                : "已开启双向高亮：下方标蓝证据支撑当前选中事实"}
            </span>
            <button
              className="underline"
              onClick={() => {
                setSelectedEvidenceId(null);
                setSelectedFactId(null);
                onClearFocusEvidence?.();
              }}
            >
              取消高亮
            </button>
          </div>
        )}

        <ul className="mt-3 grid gap-2 md:grid-cols-2">
          {detail.evidence.map((item) => {
            const highlighted = isEvidenceHighlighted(item.id);
            const chars = item.char_count ?? item.excerpt.length;
            return (
              <li
                key={item.id}
                onClick={() => {
                  setSelectedFactId(null);
                  setSelectedEvidenceId((cur) => (cur === item.id ? null : item.id));
                }}
                className={`cursor-pointer rounded-md border p-2.5 transition ${
                  highlighted
                    ? "border-[#1f3a5f] bg-slate-50 ring-2 ring-[#1f3a5f]/20"
                    : "border-line bg-white hover:border-slate-300"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium text-slate-900">{item.filename}</div>
                    <div className="mt-0.5 flex flex-wrap gap-1.5 text-[11px] text-slate-500">
                      <span className="rounded bg-slate-100 px-1.5 py-0.5">{item.source_kind}</span>
                      <span>{chars} 字</span>
                      {chars === 0 && <span className="text-rose-700">未抽出正文</span>}
                    </div>
                  </div>
                  <div className="flex shrink-0 flex-wrap gap-1.5" onClick={(e) => e.stopPropagation()}>
                    {item.source_kind !== "user_chat_claim" && (
                      <a
                        className="rounded border border-line px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-50"
                        href={evidenceOriginalUrl(detail.id, item.id)}
                      >
                        原件
                      </a>
                    )}
                    <button
                      className="rounded border border-line px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-50"
                      onClick={() =>
                        void guard(async () => {
                          const doc = await fetchEvidenceDetail(detail.id, item.id);
                          setPreviewDoc(doc);
                        })
                      }
                    >
                      全文
                    </button>
                    {canDeleteEvidence && (
                      <button
                        className="rounded border border-rose-200 px-2 py-0.5 text-[11px] text-rose-700 hover:bg-rose-50"
                        onClick={() =>
                          void guard(async () => {
                            await deleteEvidence(detail.id, item.id);
                            if (selectedEvidenceId === item.id) setSelectedEvidenceId(null);
                            await onRefresh();
                          })
                        }
                      >
                        移除
                      </button>
                    )}
                  </div>
                </div>
                {item.excerpt && <p className="mt-1.5 line-clamp-2 text-xs text-slate-600">{item.excerpt}</p>}
              </li>
            );
          })}
          {detail.evidence.length === 0 && (
            <li className="col-span-full rounded border border-slate-200 bg-slate-50 p-3 text-xs text-slate-500">
              当前暂无证据材料，请拖入文件或使用在线文本录入。
            </li>
          )}
        </ul>
      </section>

      {/* Evidence Full-Text Modal */}
      {previewDoc && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4">
          <div className="flex max-h-[85vh] w-full max-w-2xl flex-col rounded-lg border border-slate-200 bg-white shadow-xl">
            <div className="flex items-center justify-between border-b border-line px-4 py-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-900">{previewDoc.filename}</h3>
                <p className="text-xs text-slate-500">
                  {previewDoc.source_kind} · 共 {previewDoc.char_count} 字
                </p>
              </div>
              <button
                className="rounded border border-line px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
                onClick={() => setPreviewDoc(null)}
              >
                关闭
              </button>
            </div>
            <pre className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap p-4 font-sans text-xs leading-relaxed text-slate-800">
              {previewDoc.raw_text || "[无提取文本内容]"}
            </pre>
          </div>
        </div>
      )}

      {/* 3. Timeline & Three-Category Facts (Bidirectional Trace) */}
      <section className="rounded-lg border border-line bg-white p-4 shadow-sm">
        <h2 className="mb-2 font-semibold text-[#1f3a5f]">事实时间线与三类核验节点（点击节点可反查支撑证据）</h2>
        {detail.facts.some((f) => f.event_time) && (
          <ul className="mb-4 space-y-1.5 border-l-2 border-[#1f3a5f]/30 pl-3">
            {detail.facts
              .filter((fact) => fact.event_time)
              .map((fact) => {
                const hl = isFactHighlighted(fact.id, fact.evidence_ids);
                return (
                  <li
                    key={`tl-${fact.id}`}
                    onClick={() => {
                      setSelectedEvidenceId(null);
                      setSelectedFactId((cur) => (cur === fact.id ? null : fact.id));
                    }}
                    className={`cursor-pointer rounded border p-2 text-xs ${
                      hl ? "border-[#1f3a5f] bg-slate-50 ring-1 ring-[#1f3a5f]/30" : "border-slate-200 bg-white"
                    }`}
                  >
                    <span className="font-medium text-[#1f3a5f]">{fact.event_time}</span>
                    <span className="mx-1.5 text-slate-400">·</span>
                    <span className="text-slate-500">{FACT_LABEL[fact.kind] || fact.kind}</span>
                    <p className="mt-0.5 text-slate-800">{fact.content}</p>
                  </li>
                );
              })}
          </ul>
        )}
        <div className="grid gap-3 md:grid-cols-3">
          {Object.entries(FACT_LABEL).map(([kind, label]) => {
            const list = detail.facts.filter((f) => f.kind === kind);
            const pillColor =
              kind === "confirmed_fact"
                ? "text-emerald-800 bg-emerald-50 border-emerald-200"
                : kind === "user_claim"
                  ? "text-amber-800 bg-amber-50 border-amber-200"
                  : "text-slate-700 bg-slate-100 border-slate-200";
            return (
              <div key={kind} className="space-y-2">
                <div className={`inline-block rounded border px-2 py-0.5 text-xs font-medium ${pillColor}`}>
                  {label} ({list.length})
                </div>
                {list.map((fact) => {
                  const hl = isFactHighlighted(fact.id, fact.evidence_ids);
                  return (
                    <div
                      key={fact.id}
                      onClick={() => {
                        setSelectedEvidenceId(null);
                        setSelectedFactId((cur) => (cur === fact.id ? null : fact.id));
                      }}
                      className={`cursor-pointer rounded border p-2 text-xs transition ${
                        hl
                          ? "border-[#1f3a5f] bg-slate-50 ring-2 ring-[#1f3a5f]/20"
                          : "border-line bg-white hover:border-slate-300"
                      }`}
                    >
                      <p className="leading-relaxed text-slate-800">{fact.content}</p>
                      <div className="mt-1 text-[10px] text-slate-400">
                        关联证据 {fact.evidence_ids.length} 份
                      </div>
                    </div>
                  );
                })}
                {list.length === 0 && <p className="text-xs text-slate-400">暂无条目</p>}
              </div>
            );
          })}
        </div>
      </section>

      {/* 4. Legal Citations */}
      <section className="rounded-lg border border-line bg-white p-4 shadow-sm">
        <h2 className="mb-2 font-semibold text-[#1f3a5f]">法条溯源与适用分析 ({detail.citations.length})</h2>
        <div className="space-y-2">
          {detail.citations.map((item) => (
            <article key={item.id} className="rounded border border-slate-200 bg-slate-50/50 p-3 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-[#1f3a5f]">
                  《{item.statute_name}》{item.article_no}
                </span>
                <span className="rounded bg-white px-1.5 py-0.5 text-[11px] text-slate-500 border border-slate-200">
                  {item.source}
                </span>
                {!item.is_current_region && (
                  <span className="rounded border border-rose-200 bg-rose-50 px-1.5 py-0.5 text-[11px] font-medium text-rose-700">
                    旧案件地点：{item.region_code}
                  </span>
                )}
                {item.needs_verification ? (
                  <span className="rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[11px] font-medium text-amber-800">
                    待核验
                  </span>
                ) : (
                  <span className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800">
                    知识库已核验
                  </span>
                )}
              </div>
              <p className="mt-1.5 leading-relaxed text-slate-700">{item.text}</p>
              {item.conclusion && (
                <p className="mt-1 font-medium text-slate-800">对照本案：{item.conclusion}</p>
              )}
            </article>
          ))}
          {detail.citations.length === 0 && <p className="text-xs text-slate-400">尚未检索并保存法规依据。</p>}
        </div>
      </section>

      {/* 5. Three Final Deliverables + Word (.docx) & Markdown Export */}
      {detail.deliverables_ready && deliverables && (
        <section ref={deliverablesSectionRef} className="scroll-mt-3 rounded-lg border border-[#1f3a5f]/30 bg-white p-4 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
            <div>
              <h2 className="text-base font-bold text-[#1f3a5f]">劳动争议文书草稿（三件套）</h2>
              <p className="text-xs text-slate-500">
                已通过 AI 独立审查与法规核验门禁。以下人工复核状态是本机手动记录，仍不能证明文书可直接提交。
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <a
                href={deliverablesExportUrl(detail.id, docTab, "docx")}
                className="rounded bg-[#1f3a5f] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#162b47]"
              >
                导出本文 Word (.docx)
              </a>
              <a
                href={deliverablesExportUrl(detail.id, "all", "docx")}
                className="rounded border border-[#1f3a5f] px-3 py-1.5 text-xs font-medium text-[#1f3a5f] hover:bg-slate-50"
              >
                打包下载全套三份 (.docx)
              </a>
              <a
                href={deliverablesExportUrl(detail.id, docTab, "md")}
                className="rounded border border-line px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50"
              >
                下载 .md
              </a>
              <button
                className="rounded border border-line px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50"
                onClick={() => {
                  void navigator.clipboard.writeText(activeDeliverableText);
                  setCopiedDoc(true);
                  setTimeout(() => setCopiedDoc(false), 1800);
                }}
              >
                {copiedDoc ? "已复制文本" : "复制当前文书"}
              </button>
              <button
                type="button"
                aria-expanded={artifactWorkspaceOpen}
                onClick={() => setArtifactWorkspaceOpen((value) => !value)}
                className={`rounded border px-2.5 py-1.5 text-xs font-medium ${artifactWorkspaceOpen ? "border-[#1f3a5f] bg-slate-100 text-[#1f3a5f]" : "border-line text-slate-700 hover:bg-slate-50"}`}
              >
                {artifactWorkspaceOpen ? "收起版本工作区" : "版本与编辑"}
              </button>
              {detail.status === "approved" && (
                <button
                  className="rounded border border-emerald-300 bg-emerald-50 px-2.5 py-1.5 text-xs font-medium text-emerald-800 hover:bg-emerald-100"
                  onClick={() =>
                    void guard(async () => {
                      await archiveCase(detail.id);
                      await onRefresh();
                    })
                  }
                >
                  归档并沉淀策略
                </button>
              )}
            </div>
          </div>

          <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-amber-950">执业律师人工复核记录</h3>
                <p className="mt-1 max-w-3xl text-xs leading-relaxed text-amber-900">
                  此处只保存操作者填写的复核申报。本机没有账号登录，也不会核验律师身份、执业证号或电子签章；记录不是数字签名或律师资格证明。即使选择“已复核”，文件仍是草稿，提交前须由执业律师核对原件和最终文本。
                </p>
              </div>
              <span
                className={`rounded-full px-2.5 py-1 text-xs font-semibold ${
                  lawyerReview?.status === "approved"
                    ? "bg-emerald-100 text-emerald-800"
                    : lawyerReview?.status === "changes_required"
                      ? "bg-rose-100 text-rose-800"
                      : "bg-white text-amber-900"
                }`}
              >
                {lawyerReviewLoading
                  ? "正在读取记录"
                  : lawyerReview?.status === "approved"
                    ? "已记录：申报已复核"
                    : lawyerReview?.status === "changes_required"
                      ? "已记录：申报需修改"
                      : "尚无人工复核记录"}
              </span>
            </div>

            {lawyerReview?.reviewed_at && (
              <p className="mt-2 text-xs text-amber-900">
                最近记录：{lawyerReview.reviewer_name || "未填写姓名"}
                {lawyerReview.license_number ? ` · 执业证号（未验证）${lawyerReview.license_number}` : ""}
                {` · ${new Date(lawyerReview.reviewed_at).toLocaleString("zh-CN")}`}
              </p>
            )}
            {lawyerReview?.notes && (
              <p className="mt-2 whitespace-pre-wrap rounded-md bg-white/70 p-2 text-xs text-slate-700">
                复核意见：{lawyerReview.notes}
              </p>
            )}
            {!!lawyerReview?.history.length && (
              <div className="mt-3 rounded-md border border-amber-200 bg-white/60 p-3">
                <p className="text-xs font-semibold text-amber-950">复核历史（按文书版本留存）</p>
                <ul className="mt-2 space-y-2">
                  {lawyerReview.history.slice(0, 20).map((entry) => (
                    <li key={entry.id} className="border-t border-amber-100 pt-2 text-xs text-slate-700">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className={`rounded px-1.5 py-0.5 ${entry.is_current_document ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>
                          {entry.is_current_document ? "当前文书" : "旧版本"}
                        </span>
                        <span>{entry.outcome === "approved" ? "申报已复核" : "申报需修改"}</span>
                        <span>· {entry.reviewer_name}</span>
                        <span>· {new Date(entry.reviewed_at).toLocaleString("zh-CN")}</span>
                      </div>
                      {entry.notes && <p className="mt-1 whitespace-pre-wrap text-slate-600">{entry.notes}</p>}
                    </li>
                  ))}
                </ul>
                {lawyerReview.history.length > 20 && (
                  <p className="mt-2 text-[11px] text-slate-500">这里只显示最近 20 条记录。</p>
                )}
              </div>
            )}

            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <label className="text-xs font-medium text-slate-700">
                复核人姓名
                <input
                  value={reviewerName}
                  onChange={(event) => setReviewerName(event.target.value)}
                  maxLength={120}
                  autoComplete="name"
                  className="mt-1 min-h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm font-normal"
                  placeholder="填写复核人姓名"
                />
              </label>
              <label className="text-xs font-medium text-slate-700">
                律师执业证号（选填，不验证）
                <input
                  value={reviewerLicense}
                  onChange={(event) => setReviewerLicense(event.target.value)}
                  maxLength={80}
                  autoComplete="off"
                  className="mt-1 min-h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm font-normal"
                  placeholder="如需记录，请自行核对"
                />
              </label>
              <label className="text-xs font-medium text-slate-700">
                复核结果
                <select
                  value={reviewOutcome}
                  onChange={(event) => setReviewOutcome(event.target.value as LawyerReviewOutcome | "")}
                  className="mt-1 min-h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm font-normal"
                >
                  <option value="">选择复核结果</option>
                  <option value="approved">已复核（操作者申报）</option>
                  <option value="changes_required">需修改</option>
                </select>
              </label>
              <label className="text-xs font-medium text-slate-700 sm:col-span-2">
                复核意见
                <textarea
                  value={reviewNotes}
                  onChange={(event) => setReviewNotes(event.target.value)}
                  maxLength={4000}
                  rows={3}
                  className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm font-normal"
                  placeholder="记录修改意见、待核材料或复核范围"
                />
              </label>
            </div>

            {lawyerReviewError && (
              <p role="alert" className="mt-2 text-xs text-rose-700">
                {lawyerReviewError}
              </p>
            )}
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] text-amber-900">身份核验：未进行。文书导出会继续保留草稿标记。</span>
              <button
                type="button"
                onClick={() => void recordLawyerReview()}
                disabled={lawyerReviewSaving || lawyerReviewLoading || !reviewerName.trim() || !reviewOutcome}
                className="min-h-10 rounded-md bg-amber-800 px-4 py-2 text-xs font-semibold text-white hover:bg-amber-900 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {lawyerReviewSaving ? "正在保存…" : "追加复核记录"}
              </button>
            </div>
          </div>

          <div className="mt-3 flex flex-wrap gap-2">
            {(
              [
                ["plan", "1. 维权行动方案"],
                ["application", "2. 劳动仲裁申请书（草稿）"],
                ["evidence_schedule", "3. 证据目录与举证质证提纲"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                onClick={() => setDocTab(key)}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                  docTab === key
                    ? "bg-[#1f3a5f] text-white"
                    : "border border-line bg-slate-50 text-slate-700 hover:bg-slate-100"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="mt-4 rounded-lg border border-slate-200 bg-white p-5">
            <MarkdownDoc content={activeDeliverableText} />
          </div>
          {artifactWorkspaceOpen && (
            <div className="mt-4">
              <ArtifactWorkspace
                key={`${detail.id}-${docTab}`}
                caseId={detail.id}
                documentKind={docTab}
                ready={detail.deliverables_ready}
                onSaved={onRefresh}
              />
            </div>
          )}
        </section>
      )}
    </div>
  );
}
