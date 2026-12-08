"use client";

import { useState } from "react";
import { API_BASE, type CaseAnalytics, type CaseDetail } from "@/lib/types";
import { ArtifactWorkspace } from "./ArtifactWorkspace";

const TITLES: Record<string, string> = {
  civil_complaint: "民事起诉状", administrative_claim: "行政起诉 / 复议申请",
  defense_statement: "答辩状", evidence_cross_exam: "质证意见",
  criminal_defense_outline: "刑事辩护提纲", enforcement_application: "强制执行申请书",
  clause_review: "合同审查", matter_checklist: "事项清单", infringement_checklist: "侵权比对清单",
};
const DISCLAIMER = "AI 法律辅助参考，正式提交前建议由执业律师复核";
const FIELD = "rounded border border-line bg-white px-2 py-1.5 text-xs";

export function CasePracticePanel({ detail, analytics, onRefresh, guard }: {
  detail: CaseDetail;
  analytics: CaseAnalytics | null;
  onRefresh: () => Promise<void>;
  guard: (work: () => Promise<void>) => Promise<void>;
}) {
  const [kind, setKind] = useState(Object.keys(detail.draft_sections)[0] ?? "");
  const sections = detail.draft_sections[kind];
  const limitation = analytics?.statute_of_limitations;
  const fields: [string, string, string][] = detail.practice_area === "civil_litigation" ? [
    ["awareness_date", "知道或应当知道权益受损日期", "date"],
    ["infringement_date", "权益受损日期", "date"],
    ["principal", "请求本金", "number"],
    ["contractual_interest", "请求利息", "number"],
    ["contractual_penalty", "请求违约金", "number"],
  ] : detail.practice_area === "administrative_litigation" ? [
    ["decision_known_date", "知悉行政行为日期", "date"],
  ] : detail.practice_area === "criminal_defense" ? [
    ["detained_date", "羁押日期", "date"], ["court_accepted_date", "法院受理日期", "date"],
    ["judgment_received_date", "收到裁判文书日期", "date"],
  ] : [];

  async function save(path: string, method: string, body: Record<string, unknown>) {
    const response = await fetch(`${API_BASE}/api/cases/${encodeURIComponent(detail.id)}/${path}`, {
      method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!response.ok) {
      const data = await response.json();
      throw new Error(typeof data.detail === "string" ? data.detail : `保存失败 (${response.status})`);
    }
    await onRefresh();
  }

  return (
    <div className="space-y-3">
      <section className="space-y-3 rounded-lg border border-line bg-white p-4">
        <h2 className="text-sm font-semibold">{detail.practice_area_name} · {detail.party_role_name}</h2>
        <p className="text-xs text-slate-600">{detail.local_coverage_notice}</p>
        {limitation && <p className="text-xs text-slate-700">{limitation.statute} · {limitation.deadline ?? "日期待核验"}。{limitation.note}</p>}
        {analytics?.maximum_protection_period && <p className="text-xs text-slate-700">
          最长保护期间参考 · {analytics.maximum_protection_period.deadline ?? "日期待核验"}
        </p>}
        {analytics?.amounts && <p className="text-xs text-slate-700">
          本金 {analytics.amounts.principal ?? "[待核验]"} · 利息 {analytics.amounts.contractual_interest ?? "[待核验]"} ·
          违约金 {analytics.amounts.contractual_penalty ?? "[待核验]"} · 合计 {analytics.amounts.claimed_total ?? "[待核验]"}
        </p>}
        {fields.length > 0 && (
          <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
            event.preventDefault();
            const data = Object.fromEntries([...new FormData(event.currentTarget)].filter(([, value]) => value !== ""));
            void guard(() => save("analytics/inputs", "PUT", data));
          }}>
            {fields.map(([name, label, type]) => <label key={name} className="grid gap-1 text-xs">
              {label}<input className={FIELD} name={name} type={type} step={type === "number" ? "0.01" : undefined} min={type === "number" ? 0 : undefined}
                defaultValue={name === "principal" || name === "contractual_interest" || name === "contractual_penalty"
                  ? analytics?.amounts?.[name] ?? "" : analytics?.criminal_milestones?.[name] ??
                    (name === "infringement_date" ? "" : limitation?.reference_date ?? "")} />
            </label>)}
            <button className={FIELD}>保存测算要素</button>
          </form>
        )}
      </section>
      <section className="space-y-2 rounded-lg border border-line bg-white p-4">
        <h2 className="text-sm font-semibold">案卷主体</h2>
        <ul className="space-y-1 text-xs text-slate-700">
          {detail.parties.map((party) => <li key={party.id ?? party.role_label}>{party.role_label} · {party.name} {party.contact}</li>)}
        </ul>
        <form className="flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          const form = event.currentTarget;
          const input = Object.fromEntries(new FormData(form));
          void guard(async () => { await save("parties", "POST", input); form.reset(); });
        }}>
          <input className={FIELD} name="name" aria-label="主体名称" placeholder="姓名或机构名称" required maxLength={200} />
          <input className={FIELD} name="role_label" aria-label="主体角色" placeholder="原告、第三人等" required maxLength={80} />
          <select className={FIELD} name="entity_type" aria-label="主体类型">
            <option value="unknown">类型待核验</option><option value="person">自然人</option>
            <option value="organization">组织</option><option value="agency">机关</option>
          </select>
          <input className={FIELD} name="contact" aria-label="联系方式" placeholder="联系方式" maxLength={500} />
          <button className={FIELD}>添加主体</button>
        </form>
      </section>
      {sections && (
        <>
          <select className={FIELD} aria-label="选择文书类型" value={kind} onChange={(event) => setKind(event.target.value)}>
            {Object.keys(detail.draft_sections).map((value) => <option key={value} value={value}>{TITLES[value] ?? value}</option>)}
          </select>
          <ArtifactWorkspace key={kind} caseId={detail.id} documentKind={kind} title={TITLES[kind]}
            draftTemplate={[DISCLAIMER, ...[...sections, "法律依据"].map((section) => `## ${section}\n\n[待核验]`), DISCLAIMER].join("\n\n")}
            onSaved={() => void onRefresh()} />
        </>
      )}
    </div>
  );
}
