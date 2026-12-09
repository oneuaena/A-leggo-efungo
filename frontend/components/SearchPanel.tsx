"use client";

import React, { useEffect, useRef, useState } from "react";
import { searchCase, searchKb } from "@/lib/api";
import type { CaseSearchHit, KbArticle } from "@/lib/types";

const QUICK_KB_QUERIES = ["2N 赔偿金", "N+1 代通知金", "周末加班费", "未签书面合同", "第47条", "举证责任"];
const ADMIN_QUERIES = ["复议前置", "申请期限", "不履行法定职责", "政府信息公开", "国家赔偿"];

const HIT_LABEL: Record<string, string> = {
  evidence: "证据原文",
  fact: "事实节点",
  citation: "法条引用",
  war_room: "讨论室争议",
  message: "客户对话",
};

export function SearchPanel({
  caseId,
  onJumpToHit,
}: {
  caseId: string | null;
  onJumpToHit: (hit: CaseSearchHit) => void;
}) {
  const [mode, setMode] = useState<"kb" | "case">("kb");
  const [kbQuery, setKbQuery] = useState("");
  const [kbStatute, setKbStatute] = useState("");
  const [kbTopic, setKbTopic] = useState("");
  const [statutes, setStatutes] = useState<string[]>([]);
  const [topics, setTopics] = useState<string[]>([]);
  const [kbTotal, setKbTotal] = useState(0);
  const [practiceArea, setPracticeArea] = useState("");
  const [kbCoverage, setKbCoverage] = useState({ region_label: "全国法", local_coverage_status: "needs_location", local_coverage_notice: "案件地点未设置：当前仅检索全国法，请补充劳动合同履行地并核验地方规则。" });
  const [articles, setArticles] = useState<KbArticle[]>([]);
  const [kbLoading, setKbLoading] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const kbRequest = useRef(0);

  const [caseQuery, setCaseQuery] = useState("");
  const [caseScope, setCaseScope] = useState("all");
  const [caseHits, setCaseHits] = useState<CaseSearchHit[]>([]);
  const [caseLoading, setCaseLoading] = useState(false);
  const [err, setErr] = useState("");

  async function runKb(qVal: string, statVal: string, topicVal: string) {
    const request = ++kbRequest.current;
    setKbLoading(true);
    setErr("");
    try {
      const res = await searchKb({
        q: qVal,
        statute: statVal || undefined,
        topic: topicVal || undefined,
        limit: 60,
        caseId,
      });
      if (request !== kbRequest.current) return;
      setKbTotal(res.total);
      setPracticeArea(res.practice_area);
      setStatutes(res.statutes);
      setTopics(res.topics);
      setArticles(res.articles);
      setKbCoverage({
        region_label: res.region_label,
        local_coverage_status: res.local_coverage_status,
        local_coverage_notice: res.local_coverage_notice,
      });
    } catch (e) {
      if (request === kbRequest.current) setErr(e instanceof Error ? e.message : "法规检索失败");
    } finally {
      if (request === kbRequest.current) setKbLoading(false);
    }
  }

  useEffect(() => {
    setKbQuery("");
    setKbStatute("");
    setKbTopic("");
    setArticles([]);
    setStatutes([]);
    setTopics([]);
    setKbTotal(0);
    void runKb("", "", "");
    return () => { kbRequest.current += 1; };
  }, [caseId]);

  async function runCaseSearch(e?: React.FormEvent) {
    e?.preventDefault();
    if (!caseId || !caseQuery.trim()) return;
    setCaseLoading(true);
    setErr("");
    try {
      const res = await searchCase(caseId, caseQuery.trim(), caseScope);
      setCaseHits(res.hits);
    } catch (error) {
      setErr(error instanceof Error ? error.message : "案卷检索失败");
    } finally {
      setCaseLoading(false);
    }
  }

  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-white p-3 shadow-sm">
        <div className="flex gap-2">
          <button
            onClick={() => setMode("kb")}
            className={`rounded-md px-3 py-1.5 text-xs font-medium ${
              mode === "kb" ? "bg-[#1f3a5f] text-white" : "bg-slate-100 text-slate-700"
            }`}
          >
            当前案件法条检索（共 {kbTotal} 条，{kbCoverage.region_label}）
          </button>
          <button
            onClick={() => setMode("case")}
            className={`rounded-md px-3 py-1.5 text-xs font-medium ${
              mode === "case" ? "bg-[#1f3a5f] text-white" : "bg-slate-100 text-slate-700"
            }`}
          >
            当前案卷全文搜索
          </button>
        </div>
        <span className="text-xs text-slate-500">支持 BM25 混合中文分词、数字条文号与法律同义词匹配</span>
      </div>

      {err && <div className="rounded border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">{err}</div>}

      {mode === "kb" && (
        <div className="space-y-4">
          <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-950">
            {kbCoverage.local_coverage_notice}
          </div>
          <form
            className="rounded-lg border border-line bg-white p-4 shadow-sm"
            onSubmit={(e) => {
              e.preventDefault();
              void runKb(kbQuery, kbStatute, kbTopic);
            }}
          >
            <div className="flex flex-wrap gap-2">
              <input
                className="min-w-[240px] flex-1 rounded border border-line px-3 py-1.5 text-sm"
                placeholder="输入法规名称、关键词或条号"
                value={kbQuery}
                onChange={(e) => setKbQuery(e.target.value)}
              />
              <select
                className="rounded border border-line bg-white px-2.5 py-1.5 text-xs text-slate-700"
                value={kbStatute}
                onChange={(e) => {
                  setKbStatute(e.target.value);
                  void runKb(kbQuery, e.target.value, kbTopic);
                }}
              >
                <option value="">全部法规（{statutes.length} 部）</option>
                {statutes.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
              <select
                className="rounded border border-line bg-white px-2.5 py-1.5 text-xs text-slate-700"
                value={kbTopic}
                onChange={(e) => {
                  setKbTopic(e.target.value);
                  void runKb(kbQuery, kbStatute, e.target.value);
                }}
              >
                <option value="">全部专题标签</option>
                {topics.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
              <button className="rounded bg-[#1f3a5f] px-4 py-1.5 text-xs font-medium text-white">
                {kbLoading ? "检索中..." : "检索法条"}
              </button>
            </div>

            <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] text-slate-500">常用检索：</span>
              {(practiceArea === "labor_dispute" ? QUICK_KB_QUERIES : practiceArea === "administrative_litigation" ? ADMIN_QUERIES : ["申请期限", "管辖", "证据"]).map((chip) => (
                <button
                  type="button"
                  key={chip}
                  onClick={() => {
                    setKbQuery(chip);
                    void runKb(chip, kbStatute, kbTopic);
                  }}
                  className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-0.5 text-[11px] text-slate-700 hover:border-[#1f3a5f] hover:text-[#1f3a5f]"
                >
                  {chip}
                </button>
              ))}
              {(kbQuery || kbStatute || kbTopic) && (
                <button
                  type="button"
                  onClick={() => {
                    setKbQuery("");
                    setKbStatute("");
                    setKbTopic("");
                    void runKb("", "", "");
                  }}
                  className="ml-2 text-[11px] text-slate-500 underline"
                >
                  重置查看全部
                </button>
              )}
            </div>
          </form>

          <div className="space-y-2.5">
            {articles.map((art) => (
              <article key={art.id} className="rounded-lg border border-line bg-white p-4 shadow-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-[#1f3a5f]">
                      《{art.statute}》{art.article}
                    </span>
                    {art.title && <span className="text-xs font-medium text-slate-700">{art.title}</span>}
                    <span className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800">
                      {art.needs_verification || art.official_status !== "effective" ? "待核验/历史线索" : "官方原文"}
                    </span>
                    <span className="font-mono text-[10px] text-slate-400">{art.id}</span>
                  </div>
                  <button
                    className="rounded border border-line px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50"
                    onClick={() => {
                      const snippet = `《${art.statute}》${art.article}：${art.text}`;
                      void navigator.clipboard.writeText(snippet);
                      setCopiedId(art.id);
                      setTimeout(() => setCopiedId(null), 1500);
                    }}
                  >
                    {copiedId === art.id ? "已复制条文" : "复制引用"}
                  </button>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-slate-800">{art.text}</p>
                <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                  <div className="flex flex-wrap gap-1">
                    {art.topics.map((t) => (
                      <span key={t} className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">
                        {t}
                      </span>
                    ))}
                  </div>
                  <span>
                    法域：{art.jurisdiction} · 版本：{art.version_date} · 施行：{art.effective_date} ·{" "}
                    <a
                      href={art.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-[#1f3a5f] underline"
                    >
                      官方来源
                    </a>
                    {art.base_source_url && <> · <a href={art.base_source_url} target="_blank" rel="noreferrer" className="text-[#1f3a5f] underline">修正前底本</a></>}
                  </span>
                </div>
                {art.validity_note && <p className="mt-2 text-[11px] font-medium text-amber-800">{art.validity_note}</p>}
              </article>
            ))}
            {articles.length === 0 && !kbLoading && (
              <div className="rounded border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">
                没有匹配到符合条件的条文，可更换同义词或清空筛选条件重试。
              </div>
            )}
          </div>
        </div>
      )}

      {mode === "case" && (
        <div className="space-y-4">
          {!caseId ? (
            <div className="rounded-lg border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">
              请先从左侧选择或新建一个案件，再检索案卷证据、事实、法条与讨论记录。
            </div>
          ) : (
            <>
              <form className="rounded-lg border border-line bg-white p-4 shadow-sm" onSubmit={runCaseSearch}>
                <div className="flex flex-wrap gap-2">
                  <input
                    className="min-w-[220px] flex-1 rounded border border-line px-3 py-1.5 text-sm"
                    placeholder="搜索案卷全文：工资、考勤、主管、解除、服务费、加班..."
                    value={caseQuery}
                    onChange={(e) => setCaseQuery(e.target.value)}
                  />
                  <select
                    className="rounded border border-line bg-white px-2.5 py-1.5 text-xs"
                    value={caseScope}
                    onChange={(e) => setCaseScope(e.target.value)}
                  >
                    <option value="all">全部范围</option>
                    <option value="evidence">仅证据正文</option>
                    <option value="facts">仅事实节点</option>
                    <option value="citations">仅法条引用</option>
                    <option value="war_room">仅内部讨论室</option>
                    <option value="messages">仅客户对话</option>
                  </select>
                  <button className="rounded bg-[#1f3a5f] px-4 py-1.5 text-xs font-medium text-white">
                    {caseLoading ? "搜索中..." : "站内全文搜"}
                  </button>
                </div>
              </form>

              <div className="space-y-2">
                {caseHits.map((hit) => (
                  <article key={`${hit.type}-${hit.id}`} className="rounded-lg border border-line bg-white p-3 shadow-sm">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-[#1f3a5f]">
                          {HIT_LABEL[hit.type] || hit.type}
                        </span>
                        <span className="text-xs font-semibold text-slate-900">{hit.title}</span>
                      </div>
                      <button
                        className="rounded border border-[#1f3a5f]/30 px-2 py-0.5 text-[11px] text-[#1f3a5f] hover:bg-slate-50"
                        onClick={() => onJumpToHit(hit)}
                      >
                        定位查看
                      </button>
                    </div>
                    <p className="mt-1.5 text-xs leading-relaxed text-slate-700">{hit.snippet}</p>
                  </article>
                ))}
                {caseHits.length === 0 && !caseLoading && (
                  <div className="rounded border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">
                    输入关键词搜索当前案件的全部材料、事实、引用及团队讨论记录。
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
