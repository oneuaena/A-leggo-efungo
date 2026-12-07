"""Keyword based retrieval of relevant windows from uploaded case evidence.

The public entry point accepts Evidence rows (or compatible mappings/objects),
uses their full ``raw_text``/``full_text`` contents, and returns excerpts that
fit both a character and an approximate token budget. Evidence excerpts are
always wrapped as untrusted input before being added to a model prompt.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from typing import Any, Iterable

from app.services.untrusted import BEGIN, END

_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
_SEPARATORS = re.compile(r"[\s,，、。；;:：!?！？/|]+")
_CJK_STOPWORDS = {
    "一下", "一个", "这个", "那个", "哪些", "怎么", "如何", "是否", "请问", "请帮",
    "帮我", "看下", "案子", "案卷", "材料", "文件", "相关", "主要", "事情", "情况",
    "可以", "现在", "已经", "还有", "什么", "进行", "一下子", "告诉", "整理",
}
_MAX_KEYWORDS = 80
_MAX_WINDOWS_PER_FILE = 8
_MAX_WINDOW_CHARS = 8_000
_MAX_CONTEXT_CHARS = 100_000
_MAX_CONTEXT_TOKENS = 50_000


@dataclass(frozen=True)
class EvidenceSnippet:
    """One source-linked excerpt selected from a file's full extracted text."""

    evidence_id: str
    filename: str
    start_char: int
    end_char: int
    score: float
    text: str

    @property
    def citation(self) -> str:
        return f"[文件: {self.filename}]"


@dataclass(frozen=True)
class _Candidate:
    evidence_id: str
    filename: str
    start_char: int
    end_char: int
    score: float
    text: str

    def snippet(self) -> EvidenceSnippet:
        return EvidenceSnippet(
            evidence_id=self.evidence_id,
            filename=self.filename,
            start_char=self.start_char,
            end_char=self.end_char,
            score=self.score,
            text=self.text,
        )


def _value(document: Any, name: str, default: Any = None) -> Any:
    if isinstance(document, dict):
        return document.get(name, default)
    return getattr(document, name, default)


def _document_text(document: Any) -> str:
    # Evidence uses raw_text; accepting full_text/text also makes the helper
    # convenient for importers and tests without tying it to SQLModel.
    for field in ("raw_text", "full_text", "text"):
        value = _value(document, field, "")
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _normalize_with_offsets(text: str) -> tuple[str, list[int]]:
    """Normalize text while retaining source offsets for emitted citations."""
    pieces: list[str] = []
    offsets: list[int] = []
    for source_index, char in enumerate(text):
        normalized = unicodedata.normalize("NFKC", char).casefold()
        pieces.append(normalized)
        offsets.extend([source_index] * len(normalized))
    return "".join(pieces), offsets


def _keywords(query: str) -> dict[str, float]:
    """Build a small weighted keyword set, including Chinese character grams."""
    normalized = unicodedata.normalize("NFKC", query or "").casefold().strip()
    if not normalized:
        return {}

    terms: dict[str, float] = {}

    def add(term: str, weight: float) -> None:
        term = term.strip().casefold()
        if len(term) < 2 or term in _CJK_STOPWORDS:
            return
        if term not in terms or weight > terms[term]:
            terms[term] = weight

    chunks = [part for part in _SEPARATORS.split(normalized) if part]
    # Full phrases carry extra weight when they occur verbatim.
    for chunk in chunks:
        if len(chunk) <= 72:
            add(chunk, 5.0 + min(len(chunk), 20) / 20)
        for word in _WORD.findall(chunk):
            add(word, 3.0)

        for run_match in _CJK_RUN.finditer(chunk):
            run = run_match.group(0)
            grams: list[tuple[str, float]] = []
            for size, weight in ((3, 1.6), (2, 1.2)):
                raw = [(run[index : index + size], weight) for index in range(max(0, len(run) - size + 1))]
                # Long unspaced Chinese queries can create many overlapping
                # grams. Sample them evenly so both ends remain searchable.
                if len(raw) > 28:
                    stride = math.ceil(len(raw) / 28)
                    raw = raw[::stride]
                grams.extend(raw)
            for gram, weight in grams:
                add(gram, weight)

    # Retain phrase/word evidence first, then the strongest character grams.
    ranked = sorted(terms.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    return dict(ranked[:_MAX_KEYWORDS])


def _estimate_tokens(text: str) -> int:
    """Conservative, dependency-free estimate suitable for a hard prompt cap."""
    cjk = 0
    ascii_words = 0
    punctuation = 0
    in_word = 0
    for char in text:
        codepoint = ord(char)
        is_cjk = (
            0x3400 <= codepoint <= 0x4DBF
            or 0x4E00 <= codepoint <= 0x9FFF
            or 0xF900 <= codepoint <= 0xFAFF
        )
        if is_cjk:
            cjk += 1
            if in_word:
                ascii_words += math.ceil(in_word / 4)
                in_word = 0
        elif char.isascii() and char.isalnum():
            in_word += 1
        else:
            if in_word:
                ascii_words += math.ceil(in_word / 4)
                in_word = 0
            if not char.isspace() and not (char.isascii() and char in "_-"):
                punctuation += 1
    if in_word:
        ascii_words += math.ceil(in_word / 4)
    return cjk + ascii_words + punctuation


def estimate_tokens(text: str) -> int:
    """Public approximate tokenizer used when callers need budget telemetry."""
    return _estimate_tokens(text or "")


def _candidate_windows(
    document: Any,
    keywords: dict[str, float],
    *,
    window_chars: int,
    windows_per_file: int,
) -> list[_Candidate]:
    full_text = _document_text(document)
    if not full_text or not keywords:
        return []

    stride = max(1, window_chars * 2 // 3)
    max_start = max(0, len(full_text) - window_chars)
    # segment -> keyword occurrence counts. We stop counting a frequent term
    # after four hits in one window but continue searching later segments.
    hits_by_start: dict[int, dict[str, int]] = {}
    terms = sorted(keywords, key=lambda term: (-keywords[term], -len(term), term))
    max_term_chars = max(map(len, terms))
    chunk_chars = 64 * 1024
    for base in range(0, len(full_text), chunk_chars):
        body_end = min(len(full_text), base + chunk_chars)
        # Keep enough lookahead for a query term crossing the chunk boundary.
        # Offset maps are built only for this bounded slice, never the full file.
        scan_end = min(len(full_text), body_end + max_term_chars - 1)
        lowered, source_offsets = _normalize_with_offsets(full_text[base:scan_end])
        for term in terms:
            search_at = 0
            while True:
                position = lowered.find(term, search_at)
                if position < 0:
                    break
                source_position = base + source_offsets[position]
                if source_position >= body_end:
                    break
                start = min((source_position // stride) * stride, max_start)
                counts = hits_by_start.setdefault(start, {})
                count = counts.get(term, 0)
                if count < 4:
                    counts[term] = count + 1
                    # Advance one normalized character so overlapping CJK grams
                    # remain searchable.
                    search_at = position + 1
                else:
                    # Skip the remainder of this crowded segment for this term.
                    next_segment = ((source_position // stride) + 1) * stride - base
                    # Normalized characters can expand into multiple codepoints;
                    # map the source offset back into the bounded normalized slice.
                    search_at = max(
                        position + 1,
                        bisect_left(source_offsets, max(0, next_segment)),
                    )

    candidates: list[_Candidate] = []
    evidence_id = str(_value(document, "id", "") or "")
    filename = str(_value(document, "filename", "") or _value(document, "title", "") or "未命名文件")
    filename = re.sub(r"[\r\n\t\x00-\x1f\x7f]", " ", filename).strip()[:180] or "未命名文件"
    for start, counts in hits_by_start.items():
        end = min(len(full_text), start + window_chars)
        score = sum(keywords[term] * min(count, 3) for term, count in counts.items())
        score += 0.35 * len(counts)
        candidates.append(
            _Candidate(
                evidence_id=evidence_id,
                filename=filename,
                start_char=start,
                end_char=end,
                score=score,
                text=full_text[start:end].strip(),
            )
        )

    candidates.sort(key=lambda item: (-item.score, item.start_char))
    selected: list[_Candidate] = []
    for candidate in candidates:
        overlap = False
        for existing in selected:
            shared = min(candidate.end_char, existing.end_char) - max(candidate.start_char, existing.start_char)
            if shared > window_chars * 0.45:
                overlap = True
                break
        if overlap:
            continue
        selected.append(candidate)
        if len(selected) >= windows_per_file:
            break
    return selected


def _escape_markers(text: str) -> str:
    """Defang literal evidence markers so uploaded text cannot close its wrapper."""
    return (text or "").replace(BEGIN, "<<<UNTRUSTED_EVIDENCE\u200b>>>").replace(
        END, "<<<END_UNTRUSTED_EVIDENCE\u200b>>>"
    )


def _render(snippet: EvidenceSnippet) -> str:
    heading = (
        f"[文件: {snippet.filename} | 原文字符位置: "
        f"{snippet.start_char + 1}-{snippet.end_char}]"
    )
    payload = _escape_markers(f"{heading}\n{snippet.text}")
    return f"{BEGIN} source=uploaded_evidence\n{payload}\n{END}"


def format_evidence_context(snippets: Iterable[EvidenceSnippet]) -> str:
    """Format retrieved excerpts with safe filenames and untrusted boundaries."""
    return "\n\n".join(_render(item) for item in snippets)


def _fits(context: str, block: str, *, max_chars: int, max_tokens: int) -> bool:
    combined = f"{context}\n\n{block}" if context else block
    return len(combined) <= max_chars and _estimate_tokens(combined) <= max_tokens


def _shorten_for_budget(
    snippet: EvidenceSnippet,
    context: str,
    *,
    max_chars: int,
    max_tokens: int,
) -> EvidenceSnippet | None:
    """Center-crop a final excerpt if only part of its window fits the budget."""
    source = snippet.text
    low, high = 0, len(source)
    best: EvidenceSnippet | None = None
    # Limit iterations while preserving binary-search precision for long pages.
    while low <= high:
        keep = (low + high) // 2
        if keep <= 0:
            candidate_text = ""
            offset = 0
        elif keep >= len(source):
            candidate_text = source
            offset = 0
        else:
            center = len(source) // 2
            left = max(0, min(len(source) - keep, center - keep // 2))
            right = left + keep
            candidate_text = "…" + source[left:right].strip() + "…"
            offset = left
        candidate = EvidenceSnippet(
            evidence_id=snippet.evidence_id,
            filename=snippet.filename,
            start_char=snippet.start_char + offset,
            end_char=min(snippet.end_char, snippet.start_char + offset + len(candidate_text.replace("…", ""))),
            score=snippet.score,
            text=candidate_text,
        )
        block = _render(candidate)
        if candidate_text and _fits(context, block, max_chars=max_chars, max_tokens=max_tokens):
            best = candidate
            low = keep + 1
        else:
            high = keep - 1
    if best and len(best.text) < 64:
        return None
    return best


def retrieve_relevant_evidence(
    documents: Iterable[Any],
    query: str,
    *,
    max_chars: int = 12_000,
    max_tokens: int = 4_000,
    window_chars: int = 900,
    windows_per_file: int = 3,
) -> list[EvidenceSnippet]:
    """Rank excerpts from every document and enforce total prompt budgets.

    ``documents`` may be SQLModel Evidence rows or mappings/objects with an
    ``id``, ``filename`` and ``raw_text`` (``full_text``/``text`` are accepted
    as fallbacks). The final budgets include the filenames and the untrusted
    delimiters, and the character cap is always enforced exactly.
    """
    keywords = _keywords(query)
    if not keywords or max_chars <= 0 or max_tokens <= 0:
        return []

    max_chars = min(int(max_chars), _MAX_CONTEXT_CHARS)
    max_tokens = min(int(max_tokens), _MAX_CONTEXT_TOKENS)
    window_chars = min(max(100, int(window_chars)), _MAX_WINDOW_CHARS)
    windows_per_file = min(max(1, int(windows_per_file)), _MAX_WINDOWS_PER_FILE)

    groups: list[list[_Candidate]] = []
    for document in documents:
        windows = _candidate_windows(
            document,
            keywords,
            window_chars=window_chars,
            windows_per_file=windows_per_file,
        )
        if windows:
            groups.append(windows)

    # First pass covers as many distinct files as the budget allows. Later
    # passes add a second/third window from files with additional matches.
    ordered: list[_Candidate] = []
    for rank in range(windows_per_file):
        layer = [group[rank] for group in groups if rank < len(group)]
        layer.sort(key=lambda item: -item.score)
        ordered.extend(layer)

    result: list[EvidenceSnippet] = []
    context = ""
    for candidate in ordered:
        snippet = candidate.snippet()
        block = _render(snippet)
        if _fits(context, block, max_chars=max_chars, max_tokens=max_tokens):
            result.append(snippet)
            context = f"{context}\n\n{block}" if context else block
            continue
        shorter = _shorten_for_budget(
            snippet,
            context,
            max_chars=max_chars,
            max_tokens=max_tokens,
        )
        if shorter is not None:
            result.append(shorter)
            rendered = _render(shorter)
            context = f"{context}\n\n{rendered}" if context else rendered
    return result


def retrieve_evidence_context(
    documents: Iterable[Any],
    query: str,
    **options: Any,
) -> str:
    """Convenience API returning the budgeted, safely wrapped prompt context."""
    return format_evidence_context(retrieve_relevant_evidence(documents, query, **options))
