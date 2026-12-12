"use client";

import { useEffect, useState } from "react";
import { API_BASE, type CaseDetail } from "@/lib/types";

type Stage = { key: string; label: string };
type Element = {
  id: string; category: string; element: string; claim_basis: string;
  burden: string; evidence_ids: string[]; coverage: string;
};
type Round = { id: string; evidence_id: string; status: string; result: {
  issues: { quote: string; issue: string; response: string }[];
} | null };
type LitigationState = {
  track: Stage[];
  procedural_stage: string;
  jurisdiction_inputs: Record<string, string | boolean>;
  jurisdiction: { item: string; status: string; detail: string }[];
  element_groups: string[];
  elements: Element[];
  deadlines: { id: string; label: string; due_date: string; days_remaining: number }[];
  rounds: Round[];
};

const INPUT = "rounded border border-line bg-white px-2 py-1.5 text-xs";
const JURISDICTION_FIELDS: Record<string, [string, string, boolean][]> = {
  labor_dispute: [["labor_arbitration_completed", "已完成劳动仲裁", true]],
  administrative_litigation: [
    ["administrative_agency", "作出行为的机关", false], ["administrative_action", "行政行为", false],
    ["reconsideration_required", "行政复议前置", true], ["reconsideration_status", "复议办理及送达", false],
  ],
  civil_litigation: [
    ["arbitration_clause", "合同有仲裁条款", true], ["exclusive_venue", "专属管辖线索", false],
    ["defendant_domicile", "被告住所地", false], ["contract_performance_place", "合同履行地", false],
  ],
};

function formValues(form: HTMLFormElement) {
  return Object.fromEntries([...new FormData(form)].filter(([, value]) => value !== ""));
}

export function LitigationPanel({ detail, revision, guard }: {
  detail: CaseDetail;
  revision: string;
  guard: (work: () => Promise<void>) => Promise<void>;
}) {
  const path = `${API_BASE}/api/cases/${encodeURIComponent(detail.id)}/litigation`;
  const [state, setState] = useState<LitigationState | null>(null);
  const [failure, setFailure] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selectedEvidence, setSelectedEvidence] = useState("");
  const [editingElement, setEditingElement] = useState<Element>();
  const [roundEvidence, setRoundEvidence] = useState("");
  const [ledger, setLedger] = useState<{ currency: string; credit: string; debit: string; rows: number; anomalies: { row: number; reason: string }[] }>();

  useEffect(() => {
    let active = true;
    void fetch(path).then(async (response) => {
      if (!response.ok) throw new Error("无法读取程序案卷");
      const data: LitigationState = await response.json();
      if (active) { setState(data); setFailure(""); }
    }).catch((error) => { if (active) setFailure(String(error.message ?? error)); });
    return () => { active = false; };
  }, [path, refresh, revision]);

  async function request(suffix: string, method: string, body?: Record<string, unknown>) {
    const result = await fetch(path + suffix, {
      method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body),
    });
    if (!result.ok) {
      const error = await result.json();
      throw new Error(typeof error.detail === "string" ? error.detail : "程序案卷操作失败");
    }
    setRefresh((number) => number + 1);
    return result.json();
  }

  if (failure) return <p role="alert" className="text-sm text-rose-800">{failure}</p>;
  if (!state) return null;
  const position = state.track.findIndex((item) => item.key === state.procedural_stage);
  const next = state.track[position + 1];
  const evidence = detail.evidence.find((row) => row.id === selectedEvidence);
  const fields = JURISDICTION_FIELDS[detail.practice_area] ?? [];

  return (
    <details className="space-y-4 rounded-lg border border-line bg-white p-4">
      <summary className="cursor-pointer text-sm font-semibold">程序、管辖与证据审查 · {state.track[position]?.label}</summary>
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">程序节点</h3>
        <ol className="flex flex-wrap gap-2 text-xs">
          {state.track.map((item) => <li key={item.key} className={item.key === state.procedural_stage ? "font-bold text-navy" : "text-slate-500"}>{item.label}</li>)}
        </ol>
        {next && <button className={INPUT} type="button" onClick={() => void guard(async () => {
          await request("/stage", "POST", { expected: state.procedural_stage, target: next.key });
        })}>登记已进入 {next.label}</button>}
      </section>
      {fields.length > 0 && <section className="space-y-2">
        <h3 className="text-xs font-semibold">管辖与前置核验</h3>
        <ul className="space-y-1 text-xs text-slate-700">
          {state.jurisdiction.map((check) => <li key={check.item}>{check.item} · {check.detail}</li>)}
        </ul>
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
          event.preventDefault();
          const values = formValues(event.currentTarget);
          void guard(async () => {
            await request("/jurisdiction", "PUT", Object.fromEntries(
              Object.entries(values).map(([key, value]) => [key, value === "yes" ? true : value === "no" ? false : value]),
            ));
          });
        }}>
          {fields.map(([key, label, boolean]) => <label key={key} className="grid gap-1 text-xs">{label}
            {boolean ? <select name={key} className={INPUT} defaultValue={state.jurisdiction_inputs[key] === undefined ? "" : state.jurisdiction_inputs[key] ? "yes" : "no"}>
              <option value="">待核验</option><option value="yes">是</option><option value="no">否</option>
            </select> : <input name={key} className={INPUT} defaultValue={String(state.jurisdiction_inputs[key] ?? "")} maxLength={300} />}
          </label>)}
          <button className={INPUT}>保存管辖信息</button>
        </form>
      </section>}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">要件事实矩阵</h3>
        <ul className="space-y-1 text-xs">
          {state.elements.map((item) => <li key={item.id}>
            <button className="text-left underline" onClick={() => setEditingElement(item)}>
              {item.category} · {item.element} · {item.burden} · {{ unverified: "待核验", supported: "有材料", disputed: "有争议", missing: "缺材料" }[item.coverage]}
            </button>
          </li>)}
        </ul>
        <form key={editingElement?.id ?? "new"} className="flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          const form = event.currentTarget;
          const values = formValues(form);
          void guard(async () => {
            await request(`/elements/${editingElement?.id ?? "new"}`, "PUT", {
              ...values, evidence_ids: new FormData(form).getAll("evidence_ids"),
            });
            form.reset();
            setEditingElement(undefined);
          });
        }}>
          <select name="category" className={INPUT} aria-label="要件类别" defaultValue={editingElement?.category}>
            {state.element_groups.map((group) => <option key={group}>{group}</option>)}
          </select>
          <input name="claim_basis" className={INPUT} placeholder="请求权或争点依据" aria-label="请求权或争点依据" defaultValue={editingElement?.claim_basis} required />
          <input name="element" className={INPUT} placeholder="要件事实" aria-label="要件事实" defaultValue={editingElement?.element} required />
          <input name="burden" className={INPUT} placeholder="举证责任" aria-label="举证责任" defaultValue={editingElement?.burden} required />
          <select name="coverage" className={INPUT} aria-label="覆盖状态" defaultValue={editingElement?.coverage}>
            <option value="unverified">待核验</option><option value="supported">有材料</option>
            <option value="disputed">有争议</option><option value="missing">缺材料</option>
          </select>
          <select name="evidence_ids" className={INPUT} aria-label="关联证据" defaultValue={editingElement?.evidence_ids ?? []} multiple>
            {detail.evidence.map((row) => <option key={row.id} value={row.id}>{row.filename}</option>)}
          </select>
          <button className={INPUT}>{editingElement ? "保存要件" : "添加要件"}</button>
        </form>
      </section>
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">证据三性与原件状态</h3>
        <select className={INPUT} aria-label="选择证据" value={selectedEvidence} onChange={(event) => { setSelectedEvidence(event.target.value); setLedger(undefined); }}>
          <option value="">选择证据</option>
          {detail.evidence.map((row) => <option key={row.id} value={row.id}>{row.filename}</option>)}
        </select>
        {evidence && <form key={evidence.id} className="flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          const values = formValues(event.currentTarget);
          void guard(async () => { await request(`/evidence/${evidence.id}/review`, "PUT", values); });
        }}>
          {([["authenticity_risk", "真实性"], ["legality_risk", "合法性"], ["relevance", "关联性"]] as const).map(([key, label]) =>
            <input name={key} className={INPUT} key={key} aria-label={label} placeholder={label} defaultValue={evidence.probative_review?.[key]} />
          )}
          <select className={INPUT} name="original_status" aria-label="原件核验状态" defaultValue={evidence.probative_review?.original_status}>
            <option value="unverified">原件待核验</option><option value="checked">已核对原件</option><option value="unavailable">原件不可用</option>
          </select>
          <button className={INPUT}>保存三性审查</button>
          {/\.(csv|xlsx|tsv|txt)$/i.test(evidence.filename) && <button type="button" className={INPUT} onClick={() => void guard(async () => {
            setLedger(await request(`/evidence/${evidence.id}/ledger`, "GET"));
          })}>确定性核对流水</button>}
        </form>}
        {ledger && <div className="text-xs text-slate-700">
          <p>{ledger.rows} 笔 · {ledger.currency} · 收入 {ledger.credit} · 支出 {ledger.debit}</p>
          {ledger.anomalies.slice(0, 10).map((item, index) => <p key={index}>第 {item.row} 行 · {item.reason}</p>)}
        </div>}
      </section>
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">对方材料分析轮次</h3>
        <form className="flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (roundEvidence) void guard(async () => { await request(`/rounds/${roundEvidence}`, "POST"); });
        }}>
          <select className={INPUT} aria-label="对方材料" value={roundEvidence} onChange={(event) => setRoundEvidence(event.target.value)}>
            <option value="">选择对方材料</option>
            {detail.evidence.filter((row) => row.document_role && row.document_role !== "own_material").map((row) =>
              <option key={row.id} value={row.id}>{row.filename}</option>
            )}
          </select>
          <button disabled={!roundEvidence} className={INPUT}>启动 / 重试分析轮次</button>
          <button type="button" className={INPUT} onClick={() => setRefresh((number) => number + 1)}>刷新轮次</button>
        </form>
        {state.rounds.map((round) => <div key={round.id} className="rounded border border-line p-2 text-xs">
          <p>{detail.evidence.find((row) => row.id === round.evidence_id)?.filename} · {{ queued: "已排队", running: "分析中", done: "已生成草稿", failed: "分析失败", suspended: "暂停" }[round.status] ?? round.status}</p>
          {round.result?.issues.map((item, index) => <p key={index}>{item.issue} · 原文「{item.quote}」 · 拟回应 {item.response} [待核验]</p>)}
        </div>)}
      </section>
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">法定期间记录</h3>
        {state.deadlines.map((item) => <p key={item.id} className="text-xs">{item.label} · {item.due_date} · 剩余 {item.days_remaining} 天 [待核验]</p>)}
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
          event.preventDefault();
          const values = formValues(event.currentTarget);
          void guard(async () => { await request("/deadlines", "POST", values); });
        }}>
          <select name="kind" className={INPUT} aria-label="期间类型">
            <option value="civil_defense">民事答辩</option><option value="civil_appeal">民事上诉</option>
            <option value="criminal_appeal">刑事上诉</option>
            <option value="administrative_reconsideration">行政复议申请截止</option>
            <option value="administrative_filing">行政起诉截止</option>
            <option value="administrative_response">行政答复或补正截止</option><option value="disclosure">举证截止</option>
            <option value="enforcement">申请执行</option><option value="renewal">保全续封</option>
          </select>
          <label className="grid gap-1 text-xs">供估算的送达或起算日<input name="anchor_date" type="date" className={INPUT} /></label>
          <label className="grid gap-1 text-xs">文书载明的截止日<input name="due_date" type="date" className={INPUT} /></label>
          <button className={INPUT}>登记期间</button>
        </form>
      </section>
      {detail.evidence.length > 0 && <a className="inline-block text-xs text-navy underline" href={`${path}/dossier.pdf`}>下载 PDF 证据卷宗</a>}
    </details>
  );
}
