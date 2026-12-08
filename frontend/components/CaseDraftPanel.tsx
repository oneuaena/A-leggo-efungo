"use client";

import { useState } from "react";
import { API_BASE, type CaseDetail } from "@/lib/types";
import { ArtifactRequestError, getArtifactHistory } from "@/lib/artifact-api";
import { ArtifactWorkspace } from "./ArtifactWorkspace";

const TITLES: Record<string, string> = {
  civil_complaint: "民事起诉状", administrative_claim: "行政起诉 / 复议申请",
  defense_statement: "答辩状", evidence_cross_exam: "质证意见", criminal_defense_outline: "刑事辩护提纲",
  enforcement_application: "强制执行申请书", clause_review: "合同审查", matter_checklist: "事项清单",
  infringement_checklist: "侵权比对清单", property_preservation: "财产保全申请书",
  lawyer_investigation_order: "律师调查令申请书", evidence_preservation: "证据保全申请书",
  jurisdiction_objection: "管辖权异议申请书", disclosure_extension: "延期举证申请书", appeal_points: "上诉要点",
};
const DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核";

export function CaseDraftPanel({ detail, onRefresh, guard }: {
  detail: CaseDetail; onRefresh: () => Promise<void>; guard: (work: () => Promise<void>) => Promise<void>;
}) {
  const [kind, setKind] = useState(Object.keys(detail.draft_sections)[0] ?? "");
  const [revision, setRevision] = useState(0);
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
      <ArtifactWorkspace key={`${kind}:${revision}`} caseId={detail.id} documentKind={kind} title={TITLES[kind]}
        draftTemplate={[DISCLAIMER, ...[...sections, "法律依据"].map((section) => `## ${section}\n\n[待核验]`), DISCLAIMER].join("\n\n")}
        onSaved={() => void onRefresh()} />
    </details>
  );
}
