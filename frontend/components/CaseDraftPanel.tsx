"use client";

import { useEffect, useState } from "react";
import { getLawyerReview, submitLawyerReview } from "@/lib/api";
import type { LawyerReviewRecord, LawyerReviewOutcome } from "@/lib/types";
import { API_BASE, type CaseDetail, type ChatMessage } from "@/lib/types";
import { ArtifactRequestError, getArtifactHistory } from "@/lib/artifact-api";
import { ArtifactWorkspace } from "./ArtifactWorkspace";

const TITLES: Record<string, string> = {
  civil_complaint: "民事起诉状", administrative_claim: "行政起诉状",
  rights_action_plan: "个人权益办理方案", administrative_reconsideration: "行政复议申请书", contract_negotiation: "合同谈判方案",
  compliance_review: "合规审查", corporate_resolution: "公司决议草稿", ip_strategy: "知识产权保护方案",
  defense_statement: "答辩状", evidence_cross_exam: "质证意见", criminal_defense_outline: "刑事辩护提纲",
  enforcement_application: "强制执行申请书", clause_review: "合同审查", matter_checklist: "事项清单",
  infringement_checklist: "侵权比对清单", property_preservation: "财产保全申请书",
  lawyer_investigation_order: "律师调查令申请书", evidence_preservation: "证据保全申请书",
  jurisdiction_objection: "管辖权异议申请书", disclosure_extension: "延期举证申请书", appeal_points: "上诉要点",
};
const DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核";

export function CaseDraftPanel({ detail, onRefresh, guard, messages, modelReady = true }: {
  messages?: ChatMessage[]; modelReady?: boolean;
  detail: CaseDetail; onRefresh: () => Promise<void>; guard: (work: () => Promise<void>) => Promise<void>;
}) {
  const [kind, setKind] = useState(Object.keys(detail.draft_sections)[0] ?? "");
  const [revision, setRevision] = useState(0);
  const [review, setReview] = useState<LawyerReviewRecord | null>(null);
  const [reviewError, setReviewError] = useState("");
  useEffect(() => {
    let active = true;
    void getLawyerReview(detail.id).then((result) => {
      if (active) setReview(result);
    }).catch((error) => {
      if (active) setReviewError(error instanceof Error ? error.message : "读取复核记录失败");
    });
    return () => { active = false; };
  }, [detail.id, detail.updated_at, revision]);
  const sections = detail.draft_sections[kind];
  if (!sections) return null;
  return (
    <details className="space-y-2 rounded-lg border border-line bg-white p-4" open={detail.practice_area !== "labor_dispute"}>
      <summary className="text-sm font-semibold">按案卷生成及编辑文书草稿</summary>
      <div className="flex flex-wrap gap-2">
        <select className="rounded border border-line px-2 py-1.5 text-xs" aria-label="选择文书类型" value={kind}
          onChange={(event) => setKind(event.target.value)}>
          {Object.keys(detail.draft_sections).map((value) => <option key={value} value={value}>{TITLES[value] ?? value}</option>)}
        </select>
        {modelReady && <button type="button" className="rounded bg-navy px-2 py-1.5 text-xs text-white" onClick={() => void guard(async () => {
          let baseVersionId: string | null = null;
          try {
            baseVersionId = (await getArtifactHistory(detail.id, kind)).current.id;
          } catch (error) {
            if (!(error instanceof ArtifactRequestError && error.status === 404)) throw error;
          }
          const response = await fetch(`${API_BASE}/api/cases/${detail.id}/litigation/drafts/${kind}/model`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ base_version_id: baseVersionId }),
          });
          if (!response.ok) throw new Error((await response.json()).detail ?? "模型整理失败");
          setRevision((value) => value + 1);
          await onRefresh();
        })}>依据材料使用模型起草</button>}
        <button type="button" className="rounded border border-line px-2 py-1.5 text-xs" onClick={() => void guard(async () => {
          let baseVersionId: string | null = null;
          try {
            baseVersionId = (await getArtifactHistory(detail.id, kind)).current.id;
          } catch (error) {
            if (!(error instanceof ArtifactRequestError && error.status === 404)) throw error;
          }
          const response = await fetch(`${API_BASE}/api/cases/${detail.id}/litigation/drafts/${kind}`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ base_version_id: baseVersionId }),
          });
          if (!response.ok) throw new Error((await response.json()).detail ?? "无法保存草稿");
          setRevision((value) => value + 1);
          await onRefresh();
        })}>由案卷要件生成新版本</button>
      </div>
      {messages && <p className="text-xs text-slate-600">先生成案卷版本，再点“编辑当前版本”，可逐项带入你的陈述。请核对原件、期限与受理机关。</p>}
      <ArtifactWorkspace statements={messages?.filter(m => m.case_id === detail.id && m.sender === "user")}
        exportUrl={`${API_BASE}/api/cases/${detail.id}/artifacts/${kind}/export?format=docx`} key={`${kind}:${revision}`} caseId={detail.id} documentKind={kind} title={TITLES[kind]}
        draftTemplate={[DISCLAIMER, ...[...sections, "法律依据"].map((section) => `## ${section}\n\n[待核验]`), DISCLAIMER].join("\n\n")}
        onSaved={() => void onRefresh()} />
      <section className="space-y-2 rounded border border-line p-3">
        <h3 className="text-sm font-semibold">人工复核记录</h3>
        <p className="text-xs text-slate-600">
          {review?.status === "approved" ? "已记录通过" : review?.status === "changes_required" ? "已记录需修改" : "当前版本待复核"}
          {review?.reviewer_name ? ` · ${review.reviewer_name}` : ""}
        </p>
        {reviewError && <p role="alert" className="text-xs text-red-700">{reviewError}</p>}
        <form className="flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          const form = event.currentTarget;
          const values = new FormData(form);
          void guard(async () => {
            const record = await submitLawyerReview(detail.id, {
              reviewer_name: String(values.get("reviewer_name") ?? ""),
              license_number: String(values.get("license_number") ?? ""),
              outcome: String(values.get("outcome")) as LawyerReviewOutcome,
              notes: String(values.get("notes") ?? ""),
            });
            setReview(record);
            setReviewError("");
            form.reset();
          });
        }}>
          <input className="rounded border border-line px-2 py-1 text-xs" name="reviewer_name" placeholder="复核人姓名" aria-label="复核人姓名" required />
          <input className="rounded border border-line px-2 py-1 text-xs" name="license_number" placeholder="执业证号（选填）" aria-label="执业证号" />
          <select className="rounded border border-line px-2 py-1 text-xs" name="outcome" aria-label="复核结论">
            <option value="changes_required">需要修改</option><option value="approved">复核通过</option>
          </select>
          <input className="rounded border border-line px-2 py-1 text-xs" name="notes" placeholder="复核意见（选填）" aria-label="复核意见" />
          <button className="rounded border border-line px-2 py-1 text-xs">保存复核记录</button>
        </form>
      </section>
    </details>
  );
}
