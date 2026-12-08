"use client";

import React, { useState } from "react";
import { generateMockHearing, submitMockAnswer } from "@/lib/api";
import type { CaseDetail, HearingDrill } from "@/lib/types";

export function MockHearingPanel({
  detail,
  drills,
  onDrillsUpdated,
}: {
  detail: CaseDetail;
  drills: HearingDrill[];
  onDrillsUpdated: (next: HearingDrill[]) => void;
}) {
  const [generating, setGenerating] = useState(false);
  const [submittingId, setSubmittingId] = useState<string | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [showRef, setShowRef] = useState<Record<string, boolean>>({});
  const [error, setError] = useState("");

  if (detail.document_kinds.includes("application") && !detail.deliverables_ready) {
    return (
      <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-6 text-sm text-amber-950">
        <h2 className="font-semibold text-amber-900">等待案卷审查</h2>
        <p className="mt-2 text-xs leading-relaxed">
          只有在案件完成证据缺口闭合、通过独立审查并签发维权方案及仲裁申请书后，团队才可结合定稿证据链为您生成拟真庭审发问预演与作答点评。
        </p>
      </div>
    );
  }

  async function handleGenerate() {
    setError("");
    setGenerating(true);
    try {
      const next = await generateMockHearing(detail.id);
      onDrillsUpdated(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成庭前模拟问询失败");
    } finally {
      setGenerating(false);
    }
  }

  async function handleAnswer(drillId: string) {
    const text = (answers[drillId] ?? drills.find((d) => d.id === drillId)?.user_answer ?? "").trim();
    if (!text) return;
    setError("");
    setSubmittingId(drillId);
    try {
      const updated = await submitMockAnswer(detail.id, drillId, text);
      onDrillsUpdated(drills.map((d) => (d.id === drillId ? updated : d)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交庭审应答点评失败");
    } finally {
      setSubmittingId(null);
    }
  }

  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-white p-4 shadow-sm">
        <div>
          <h2 className="font-semibold text-[#1f3a5f]">{detail.practice_area_name}庭前演练</h2>
          <p className="text-xs text-slate-500">
            按我方立场「{detail.party_role_name}」和卷内材料生成发问与作答点评。
          </p>
        </div>
        <button
          disabled={generating}
          onClick={() => void handleGenerate()}
          className="rounded bg-[#1f3a5f] px-4 py-2 text-xs font-medium text-white hover:bg-[#162b47] disabled:opacity-50"
        >
          {generating ? "模型生成问询中..." : drills.length > 0 ? "重新生成模拟问询题组" : "生成庭前模拟问询"}
        </button>
      </div>

      {error && (
        <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">{error}</div>
      )}

      {drills.length === 0 ? (
        <div className="rounded-lg border border-slate-200 bg-white p-8 text-center text-xs text-slate-500">
          生成题组后，可以逐题提交练习回答。
        </div>
      ) : (
        <div className="space-y-4">
          {drills.map((drill, idx) => {
            const isOpposing = drill.role.includes("律师") || drill.role.includes("被申请");
            const currentAns = answers[drill.id] ?? drill.user_answer ?? "";
            const fb = drill.ai_feedback_detail;
            return (
              <article key={drill.id} className="rounded-lg border border-line bg-white p-4 shadow-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-bold text-slate-400">Q{idx + 1}</span>
                    <span
                      className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                        isOpposing
                          ? "border border-rose-200 bg-rose-50 text-rose-800"
                          : "border border-[#1f3a5f]/30 bg-slate-100 text-[#1f3a5f]"
                      }`}
                    >
                      {drill.role}
                    </span>
                  </div>
                  <button
                    className="text-xs text-[#1f3a5f] underline"
                    onClick={() => setShowRef((prev) => ({ ...prev, [drill.id]: !prev[drill.id] }))}
                  >
                    {showRef[drill.id] ? "隐藏参考应答口径" : "查看参考应答口径"}
                  </button>
                </div>

                <p className="mt-2.5 text-sm font-medium leading-relaxed text-slate-900">{drill.question}</p>

                <div className="mt-2.5 grid gap-2 text-xs md:grid-cols-2">
                  <div className="rounded border border-amber-200 bg-amber-50/70 p-2 text-amber-900">
                    <span className="font-semibold">考察风险点：</span>
                    {drill.risk_point || "核查庭审陈诉一致性"}
                  </div>
                  <div className="rounded border border-rose-200 bg-rose-50/60 p-2 text-rose-900">
                    <span className="font-semibold">切忌踩坑：</span>
                    {drill.caution || "切勿脱离证据直接做无根据自认"}
                  </div>
                </div>

                {drill.evidence_refs.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5 text-[11px]">
                    <span className="text-slate-500">可引证据：</span>
                    {drill.evidence_refs.map((ref) => (
                      <span key={ref} className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">
                        {ref}
                      </span>
                    ))}
                  </div>
                )}

                {showRef[drill.id] && (
                  <div className="mt-3 rounded border border-emerald-200 bg-emerald-50/60 p-3 text-xs leading-relaxed text-emerald-950">
                    <div className="font-semibold text-emerald-900">稳健参考应答：</div>
                    <p className="mt-1">{drill.suggested_answer}</p>
                  </div>
                )}

                <div className="mt-3 space-y-2 border-t border-slate-100 pt-3">
                  <textarea
                    rows={3}
                    className="w-full rounded border border-line p-2 text-xs"
                    placeholder="在这里模拟当庭回答此问题，提交后查看作答点评…"
                    value={currentAns}
                    onChange={(e) => setAnswers((prev) => ({ ...prev, [drill.id]: e.target.value }))}
                  />
                  <div className="flex justify-end">
                    <button
                      disabled={submittingId === drill.id || !currentAns.trim()}
                      onClick={() => void handleAnswer(drill.id)}
                      className="rounded bg-[#1f3a5f] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40"
                    >
                      {submittingId === drill.id ? "AI 点评打分中..." : "提交预演作答并点评"}
                    </button>
                  </div>
                </div>

                {fb && (
                  <div className="mt-3 rounded-md border border-slate-200 bg-slate-50 p-3 text-xs">
                    <div className="flex items-center gap-2">
                      <span
                        className={`rounded px-2 py-0.5 font-bold ${
                          fb.score >= 80
                            ? "bg-emerald-100 text-emerald-900"
                            : fb.score >= 60
                              ? "bg-amber-100 text-amber-900"
                              : "bg-rose-100 text-rose-900"
                        }`}
                      >
                        得分 {fb.score} / 100
                      </span>
                      <span className="font-semibold text-slate-800">{fb.verdict}</span>
                    </div>
                    {fb.strengths.length > 0 && (
                      <div className="mt-2 text-emerald-800">
                        <strong>稳健要点：</strong>
                        {fb.strengths.join("；")}
                      </div>
                    )}
                    {fb.risks.length > 0 && (
                      <div className="mt-1 text-rose-800">
                        <strong>潜在破绽：</strong>
                        {fb.risks.join("；")}
                      </div>
                    )}
                    <div className="mt-2 rounded border border-slate-200 bg-white p-2 text-slate-800">
                      <strong>示范改写建议：</strong>
                      {fb.improved_answer}
                    </div>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
