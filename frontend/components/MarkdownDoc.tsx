"use client";

import React from "react";

const DISCLAIMER_TEXT = "AI 法律辅助参考，正式提交前建议由执业律师复核";

function renderInline(text: string): React.ReactNode[] {
  const tokens: React.ReactNode[] = [];
  // Match [待核验], **bold**, or `code`
  const pattern = /(\[待核验\]|\*\*[^*]+\*\*|`[^`]+`)/g;
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let key = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIdx) {
      tokens.push(text.slice(lastIdx, match.index));
    }
    const seg = match[0];
    if (seg === "[待核验]") {
      tokens.push(
        <span
          key={`uv-${key++}`}
          className="mx-0.5 inline-flex items-center rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[11px] font-semibold text-amber-800"
        >
          待核验
        </span>
      );
    } else if (seg.startsWith("**") && seg.endsWith("**")) {
      tokens.push(
        <strong key={`b-${key++}`} className="font-semibold text-slate-900">
          {seg.slice(2, -2)}
        </strong>
      );
    } else if (seg.startsWith("`") && seg.endsWith("`")) {
      tokens.push(
        <code
          key={`c-${key++}`}
          className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[12px] text-slate-800"
        >
          {seg.slice(1, -1)}
        </code>
      );
    }
    lastIdx = match.index + seg.length;
  }
  if (lastIdx < text.length) {
    tokens.push(text.slice(lastIdx));
  }
  return tokens;
}

function isTableRow(line: string): boolean {
  const trimmed = line.trim();
  return trimmed.startsWith("|") && trimmed.endsWith("|") && trimmed.length >= 3;
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!isTableRow(trimmed)) return false;
  const cells = trimmed
    .slice(1, -1)
    .split("|")
    .map((c) => c.trim());
  return cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function parseTableCells(line: string): string[] {
  return line
    .trim()
    .slice(1, -1)
    .split("|")
    .map((c) => c.trim());
}

export function MarkdownDoc({ content }: { content: string }) {
  const lines = (content || "").replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;
  let blockKey = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const line = raw.trim();

    if (!line) {
      i += 1;
      continue;
    }

    if (line === DISCLAIMER_TEXT) {
      blocks.push(
        <div
          key={`disc-${blockKey++}`}
          className="my-2 flex items-center gap-2 rounded-md border border-amber-200 bg-amber-50/70 px-3 py-1.5 text-xs font-medium text-amber-900"
        >
          <span className="inline-block h-1.5 w-1.5 rounded-full bg-amber-500" />
          <span>{DISCLAIMER_TEXT}</span>
        </div>
      );
      i += 1;
      continue;
    }

    if (/^-{3,}$/.test(line)) {
      blocks.push(<hr key={`hr-${blockKey++}`} className="my-4 border-slate-200" />);
      i += 1;
      continue;
    }

    if (line.startsWith("### ")) {
      blocks.push(
        <h3 key={`h3-${blockKey++}`} className="mt-4 mb-1.5 text-sm font-semibold text-[#1f3a5f]">
          {renderInline(line.slice(4))}
        </h3>
      );
      i += 1;
      continue;
    }

    if (line.startsWith("## ")) {
      blocks.push(
        <h2
          key={`h2-${blockKey++}`}
          className="mt-5 mb-2 border-b border-slate-200 pb-1 text-base font-bold text-[#1f3a5f]"
        >
          {renderInline(line.slice(3))}
        </h2>
      );
      i += 1;
      continue;
    }

    if (line.startsWith("# ")) {
      blocks.push(
        <h1 key={`h1-${blockKey++}`} className="mt-2 mb-3 text-lg font-bold tracking-tight text-slate-900">
          {renderInline(line.slice(2))}
        </h1>
      );
      i += 1;
      continue;
    }

    // Markdown table
    if (isTableRow(line) && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = parseTableCells(line);
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && isTableRow(lines[i])) {
        bodyRows.push(parseTableCells(lines[i]));
        i += 1;
      }
      blocks.push(
        <div key={`tbl-${blockKey++}`} className="my-3 overflow-x-auto rounded-lg border border-slate-200">
          <table className="min-w-full border-collapse text-left text-xs">
            <thead className="bg-slate-50 text-slate-700">
              <tr>
                {headers.map((h, idx) => (
                  <th key={idx} className="border-b border-slate-200 px-3 py-2 font-semibold">
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 bg-white">
              {bodyRows.map((row, rIdx) => (
                <tr key={rIdx} className="hover:bg-slate-50/60">
                  {headers.map((_, cIdx) => (
                    <td key={cIdx} className="px-3 py-2 align-top text-slate-700">
                      {renderInline(row[cIdx] ?? "")}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Blockquote
    if (line.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push(
        <blockquote
          key={`bq-${blockKey++}`}
          className="my-2.5 rounded-r-md border-l-4 border-[#1f3a5f]/50 bg-slate-50 px-3 py-2 text-xs leading-relaxed text-slate-700"
        >
          {quoteLines.map((ql, idx) => (
            <p key={idx} className={idx > 0 ? "mt-1" : ""}>
              {renderInline(ql)}
            </p>
          ))}
        </blockquote>
      );
      continue;
    }

    // Unordered list (also handle 2-space indented sub-bullets cleanly)
    if (/^[-*]\s+/.test(line)) {
      const items: { indent: boolean; text: string }[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const isIndented = /^\s{2,}[-*]\s+/.test(lines[i]);
        items.push({ indent: isIndented, text: lines[i].trim().replace(/^[-*]\s+/, "") });
        i += 1;
      }
      blocks.push(
        <ul key={`ul-${blockKey++}`} className="my-2 space-y-1 text-sm leading-relaxed text-slate-700">
          {items.map((item, idx) => (
            <li key={idx} className={`flex items-start gap-2 ${item.indent ? "pl-5 text-xs" : ""}`}>
              <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-[#1f3a5f]/70" />
              <span>{renderInline(item.text)}</span>
            </li>
          ))}
        </ul>
      );
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(line)) {
      const items: { num: string; text: string }[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const trimmed = lines[i].trim();
        const m = /^(\d+)\.\s+(.*)$/.exec(trimmed);
        if (m) {
          items.push({ num: m[1], text: m[2] });
        }
        i += 1;
      }
      blocks.push(
        <ol key={`ol-${blockKey++}`} className="my-2 space-y-1.5 text-sm leading-relaxed text-slate-700">
          {items.map((item, idx) => (
            <li key={idx} className="flex items-start gap-2">
              <span className="min-w-[1.25rem] font-semibold text-[#1f3a5f]">{item.num}.</span>
              <span>{renderInline(item.text)}</span>
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Regular paragraph
    blocks.push(
      <p key={`p-${blockKey++}`} className="my-1.5 text-sm leading-relaxed text-slate-700">
        {renderInline(line)}
      </p>
    );
    i += 1;
  }

  return <div className="space-y-0.5">{blocks}</div>;
}
