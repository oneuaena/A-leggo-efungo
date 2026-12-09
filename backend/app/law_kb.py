"""Hybrid BM25, CJK bigram, and legal-synonym retrieval over the local statute JSON."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import lru_cache

from app.config import BACKEND_ROOT
from app.practice_areas import DEFAULT_PRACTICE_AREA, get_area

KB_PATH = BACKEND_ROOT / "data" / "labor_law_kb.json"

REGION_LABELS = {
    "UNSET": "地点未设置",
    "CN": "全国法",
    "GD": "广东省",
    "440300": "深圳市",
    "330100": "杭州市",
    "310000": "上海市",
}
REGION_CODES = frozenset(REGION_LABELS)
REGION_ARTICLE_JURISDICTIONS = {
    "UNSET": frozenset({"CN"}),
    "CN": frozenset({"CN"}),
    "GD": frozenset({"CN", "GD"}),
    "440300": frozenset({"CN", "GD", "440300"}),
    "330100": frozenset({"CN"}),
    "310000": frozenset({"CN"}),
}


def normalize_region_code(region_code: str | None) -> str:
    candidate = (region_code or "UNSET").strip().upper()
    return candidate if candidate in REGION_CODES else "UNSET"


def region_coverage(region_code: str | None, practice_area: str = DEFAULT_PRACTICE_AREA) -> dict[str, str]:
    code = normalize_region_code(region_code)
    area = get_area(practice_area)
    if area and area.slug != DEFAULT_PRACTICE_AREA:
        return {
            "region_code": code,
            "region_label": REGION_LABELS[code],
            "local_coverage_status": "national_only" if area.has_knowledge_base else area.coverage_status,
            "local_coverage_notice": area.coverage_notice,
        }
    statuses = {
        "UNSET": (
            "needs_location",
            "案件地点未设置：当前仅检索全国法，请补充劳动合同履行地并核验地方规则。",
        ),
        "CN": ("national_only", "当前仅检索全国法；如案件涉及地方规则，请设置实际劳动合同履行地。"),
        "GD": (
            "partial_official_text",
            "已检索全国法和已核对的广东省工资支付条文；地方覆盖不完整。若履行地在深圳，请改选深圳；其他地方规则仍需核验。",
        ),
        "440300": (
            "partial_official_text",
            "已检索全国法、广东省工资支付条文和已核对的深圳市条文；知识库仅覆盖列出的条款，冲突和其他地方规则需人工核验。",
        ),
        "330100": (
            "needs_review",
            "已按杭州地点过滤为全国法；杭州地方规则尚未纳入已核验知识库，需人工核验。",
        ),
        "310000": (
            "needs_review",
            "已按上海地点过滤为全国法；上海地方规则尚未纳入已核验知识库，需人工核验。",
        ),
    }
    status, notice = statuses[code]
    return {
        "region_code": code,
        "region_label": REGION_LABELS[code],
        "local_coverage_status": status,
        "local_coverage_notice": notice,
    }


def _in_region(item: dict, region_code: str | None) -> bool:
    return article_in_region(item, region_code)


def article_in_region(item: dict, region_code: str | None) -> bool:
    code = normalize_region_code(region_code)
    jurisdiction = item.get("jurisdiction") or "CN"
    return jurisdiction in REGION_ARTICLE_JURISDICTIONS[code]

_CN_DIGITS = "零一二三四五六七八九"

_LABOR_SYNONYMS: dict[str, list[str]] = {
    "2n": ["第八十七条", "赔偿金", "二倍", "违法解除", "illegal_dismissal", "compensation_2n"],
    "2N": ["第八十七条", "赔偿金", "二倍", "违法解除", "illegal_dismissal", "compensation_2n"],
    "双倍赔偿": ["第八十七条", "第四十八条", "违法解除", "赔偿金", "二倍"],
    "违法辞退": ["第四十八条", "第八十七条", "第四十三条", "第四十二条", "违法解除", "赔偿金"],
    "违法解雇": ["第四十八条", "第八十七条", "违法解除", "赔偿金"],
    "非法辞退": ["第四十八条", "第八十七条", "违法解除", "赔偿金"],
    "暴力裁员": ["第四十条", "第四十一条", "第四十八条", "第八十七条", "违法解除"],
    "n+1": ["第四十条", "第四十七条", "提前三十日", "额外支付一个月工资", "经济补偿"],
    "N+1": ["第四十条", "第四十七条", "提前三十日", "额外支付一个月工资", "经济补偿"],
    "代通知金": ["第四十条", "提前三十日", "额外支付一个月工资"],
    "加班费": ["第四十四条", "第十三条", "延长工作时间", "休息日", "法定休假日", "overtime"],
    "加班工资": ["第四十四条", "第十三条", "延长工作时间", "百分之一百五十", "百分之二百", "百分之三百", "overtime"],
    "996": ["第三十六条", "第四十一条", "第四十四条", "三十六小时", "working_hours", "overtime"],
    "周末加班": ["第三十八条", "第四十四条", "第十三条", "休息日", "补休", "百分之二百", "200%"],
    "节假日加班": ["第四十四条", "第十三条", "法定休假日", "百分之三百", "300%"],
    "150%": ["第四十四条", "第十三条", "百分之一百五十", "延长工作时间"],
    "200%": ["第四十四条", "第十三条", "百分之二百", "休息日"],
    "300%": ["第四十四条", "第十三条", "百分之三百", "法定休假日"],
    "调休": ["第四十四条", "第十三条", "补休", "休息日"],
    "未签合同": ["第十条", "第十四条", "第八十二条", "未订立书面劳动合同", "二倍工资", "unwritten_contract"],
    "不签合同": ["第十条", "第十四条", "第八十二条", "未订立书面劳动合同", "二倍工资"],
    "双倍工资": ["第八十二条", "二倍的工资", "每月支付", "书面劳动合同"],
    "二倍工资": ["第八十二条", "第十四条", "每月支付", "written_contract", "unwritten_contract"],
    "无固定期限": ["第十四条", "连续订立", "满一年", "unwritten_contract"],
    "欠薪": ["第五十条", "第三十条", "第八十五条", "第六条", "第七条", "第九条", "拖欠", "wage_arrears"],
    "拖欠工资": ["第五十条", "第三十条", "第八十五条", "第七条", "克扣", "无故拖欠"],
    "克扣": ["第五十条", "第十五条", "第九十一条", "wage_arrears"],
    "工资条": ["第六条", "个人工资清单", "书面记录"],
    "工资清单": ["第六条", "工资支付", "两年以上备查"],
    "台账": ["第六条", "第三十九条", "书面记录", "保存两年以上", "用人单位掌握"],
    "离职证明": ["第五十条", "解除或者终止劳动合同的证明", "十五日内", "档案和社会保险"],
    "试用期": ["第十九条", "第二十条", "第二十一条", "第三十九条", "probation"],
    "孕期": ["第四十二条", "女职工", "产期", "哺乳期", "special_protection"],
    "三期": ["第四十二条", "孕期", "产期", "哺乳期", "special_protection"],
    "工会": ["第四十三条", "第四十一条", "事先将理由通知工会", "union_notice"],
    "举证倒置": ["第六条", "第三十九条", "用人单位掌握", "不利后果", "burden_of_proof"],
    "时效": ["第二十七条", "第八十二条", "一年", "arbitration_limitation"],
    "管辖": ["第二十一条", "履行地", "用人单位所在地", "arbitration_venue"],
    "被迫离职": ["第三十八条", "第四十六条", "第四十七条", "未及时足额支付劳动报酬", "经济补偿"],
    "被迫解除": ["第三十八条", "第四十六条", "第四十七条", "经济补偿"],
    "支付令": ["第三十条", "人民法院", "支付令"],
    "一裁终局": ["第四十七条", "第四十八条", "第四十九条", "终局裁决", "final_award"],
    "撤销裁决": ["第四十九条", "终局裁决", "中级人民法院"],
    "最低工资": ["第四十八条", "第二十条", "最低工资标准"],
    "同工同酬": ["第十一条", "第十八条", "第四十六条", "约定不明确"],
}


def _int_to_cn(num: int) -> str:
    if num <= 0 or num >= 10000:
        return str(num)
    if num >= 1000:
        thousands, remainder = divmod(num, 1000)
        if not remainder:
            return _CN_DIGITS[thousands] + "千"
        rest = _int_to_cn(remainder)
        if remainder < 100:
            rest = "零" + ("一" if 10 <= remainder < 20 else "") + rest
        return _CN_DIGITS[thousands] + "千" + rest
    hundreds, rem = divmod(num, 100)
    tens, ones = divmod(rem, 10)
    parts: list[str] = []
    if hundreds:
        parts.append(_CN_DIGITS[hundreds] + "百")
        if tens == 0 and ones > 0:
            parts.append("零")
    if tens:
        if tens == 1 and not hundreds:
            parts.append("十")
        else:
            parts.append(_CN_DIGITS[tens] + "十")
    if ones:
        parts.append(_CN_DIGITS[ones])
    return "".join(parts)


def _normalize_article_refs(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        val = int(match.group(1))
        return f"第{_int_to_cn(val)}条"

    text = re.sub(r"第?\s*(\d{1,4})\s*条", _repl, text or "")
    return text


def _tokenize(text: str) -> list[str]:
    norm = _normalize_article_refs(text).lower()
    tokens: list[str] = []
    for chunk in re.findall(r"[a-z0-9_+%-]+|[\u4e00-\u9fff]+", norm):
        tokens.append(chunk)
        if re.fullmatch(r"[\u4e00-\u9fff]+", chunk) and len(chunk) >= 2:
            for size in (2, 3):
                if len(chunk) >= size:
                    for idx in range(len(chunk) - size + 1):
                        tokens.append(chunk[idx : idx + size])
    return tokens


_SYNONYMS_BY_AREA = {
    "labor_dispute": _LABOR_SYNONYMS,
    "civil_litigation": {"借款": ["借贷", "借款合同"], "违约": ["违约责任", "违约金"]},
    "administrative_litigation": {"复议": ["行政复议", "前置程序"]},
    "enforcement": {"执行": ["生效法律文书", "执行依据"]},
}


@lru_cache(maxsize=16)
def load_articles(practice_area: str = DEFAULT_PRACTICE_AREA) -> tuple[dict, ...]:
    area = get_area(practice_area)
    if area is None or not area.has_knowledge_base:
        return ()
    path = KB_PATH if area.slug == DEFAULT_PRACTICE_AREA else KB_PATH.parent / area.knowledge_base
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    if not isinstance(payload, dict):
        return ()
    required = ("id", "statute", "article", "text", "jurisdiction", "source_url", "version_date", "effective_date")
    return tuple(
        entry for entry in payload.get("articles", [])
        if isinstance(entry, dict) and all(entry.get(key) for key in required)
        and type(entry.get("needs_verification")) is bool
        and (not area.knowledge_base_parts or entry.get("part") in area.knowledge_base_parts)
    )


def has_verified_kb(practice_area: str) -> bool:
    return any(not entry["needs_verification"] for entry in load_articles(practice_area))


@lru_cache(maxsize=16)
def _bm25_index(practice_area: str) -> dict:
    articles = load_articles(practice_area)
    doc_tfs: list[Counter[str]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()
    for item in articles:
        weighted_text = " ".join(
            [
                (item.get("statute") or "") * 2,
                (item.get("article") or "") * 4,
                (item.get("title") or "") * 3,
                " ".join(item.get("topics") or []) * 2,
                item.get("text") or "",
            ]
        )
        toks = _tokenize(weighted_text)
        tf = Counter(toks)
        doc_tfs.append(tf)
        doc_lens.append(max(1, len(toks)))
        for term in tf:
            df[term] += 1
    avgdl = sum(doc_lens) / max(1, len(doc_lens))
    return {
        "articles": articles,
        "tfs": doc_tfs,
        "lens": doc_lens,
        "df": df,
        "avgdl": avgdl,
        "n": len(articles),
    }


def clear_cache() -> None:
    load_articles.cache_clear()
    _bm25_index.cache_clear()
    _verified_citation_pairs.cache_clear()


def get_article(article_id: str, *, practice_area: str = DEFAULT_PRACTICE_AREA) -> dict | None:
    for item in load_articles(practice_area):
        if item.get("id") == article_id:
            return item
    return None


def known_article_labels(practice_area: str = DEFAULT_PRACTICE_AREA) -> set[str]:
    labels: set[str] = set()
    for item in load_articles(practice_area):
        statute = item.get("statute") or ""
        article = item.get("article") or ""
        labels.add(article)
        labels.add(f"{statute}{article}")
    return labels


ARTICLE_REF = r"第[ \t]*[零〇一二三四五六七八九十百千两0-9０-９]+[ \t]*条(?:之[零一二三四五六七八九十0-9０-９]+)?"


@lru_cache(maxsize=16)
def _verified_citation_pairs(practice_area: str) -> set[tuple[str, str]]:
    return {
        (name, entry["article"])
        for entry in load_articles(practice_area) if not entry["needs_verification"]
        for name in (entry["statute"], entry["statute"].removeprefix("中华人民共和国"))
    }


def has_unverified_article_reference(text: str, practice_area: str) -> bool:
    """Match each non-labor reference to its named statute, including added articles."""
    verified = _verified_citation_pairs(practice_area)
    named = re.compile(rf"《([^》\n]+)》[ \t]*({ARTICLE_REF})")
    valid_positions = {
        match.start(2) for match in named.finditer(text)
        if (match[1], _normalize_article_refs(match[2]).replace(" ", "").replace("\t", "")) in verified
    }
    return any(match.start() not in valid_positions for match in re.finditer(ARTICLE_REF, text))


def list_kb_meta(*, region_code: str | None = "UNSET", practice_area: str = DEFAULT_PRACTICE_AREA) -> dict:
    articles = [item for item in load_articles(practice_area) if _in_region(item, region_code)]
    statutes = sorted({item.get("statute") or "" for item in articles if item.get("statute")})
    topics = sorted({topic for item in articles for topic in (item.get("topics") or [])})
    return {
        "total": len(articles),
        "statutes": statutes,
        "topics": topics,
    }


def _match_statutes(articles: tuple[dict, ...], query: str | None) -> set[str] | None:
    if not query:
        return None
    names = {entry["statute"] for entry in articles}
    exact = {name for name in names if query in {name, name.removeprefix("中华人民共和国")}}
    return exact or {name for name in names if query in name}


def browse_articles(
    *,
    statute: str | None = None,
    topic: str | None = None,
    limit: int = 100,
    region_code: str | None = "UNSET",
    practice_area: str = DEFAULT_PRACTICE_AREA,
) -> list[dict]:
    out = []
    articles = load_articles(practice_area)
    statutes = _match_statutes(articles, statute)
    for item in articles:
        if not _in_region(item, region_code):
            continue
        if statutes is not None and item["statute"] not in statutes:
            continue
        if topic and topic not in (item.get("topics") or []):
            continue
        out.append(dict(item))
    return out[: max(1, limit)]


def _expand_query(needle: str, practice_area: str) -> tuple[str, list[str]]:
    normalized = _normalize_article_refs(needle)
    extras: list[str] = []
    lowered = normalized.lower()
    for alias, targets in _SYNONYMS_BY_AREA.get(practice_area, {}).items():
        if alias.lower() in lowered:
            extras.extend(targets)
    return normalized, extras


def search(
    *,
    query: str = "",
    topics: list[str] | None = None,
    article: str | None = None,
    statute: str | None = None,
    limit: int = 8,
    region_code: str | None = "UNSET",
    practice_area: str = DEFAULT_PRACTICE_AREA,
) -> list[dict]:
    topics = topics or []
    needle = (query or "").strip()
    norm_article = _normalize_article_refs(article) if article else None
    if norm_article and norm_article.isdigit():
        norm_article = f"第{_int_to_cn(int(norm_article))}条"

    idx = _bm25_index(practice_area)
    articles = idx["articles"]
    statutes = _match_statutes(articles, statute)
    n_docs = max(1, idx["n"])
    avgdl = max(1.0, idx["avgdl"])

    norm_needle, syn_extras = _expand_query(needle, practice_area)
    raw_terms = [t for t in re.split(r"[\s,，、；;]+", norm_needle) if t]
    query_tokens = _tokenize(norm_needle)
    syn_tokens = _tokenize(" ".join(syn_extras)) if syn_extras else []

    expanded_topics = set(topics)
    for item in syn_extras:
        expanded_topics.add(item)

    scored: list[tuple[float, dict]] = []
    k1, b = 1.4, 0.75

    for i, item in enumerate(articles):
        if not _in_region(item, region_code):
            continue
        item_statute = item.get("statute") or ""
        item_art = item.get("article") or ""
        if norm_article and norm_article not in item_art and item_art != norm_article:
            continue
        if statutes is not None and item_statute not in statutes:
            continue

        item_topics = set(item.get("topics") or [])
        topic_overlap = item_topics & set(topics)
        syn_topic_overlap = item_topics & expanded_topics
        if topics and not topic_overlap and not needle and not norm_article and not statute:
            continue

        blob = " ".join(
            [
                item_statute,
                item_art,
                item.get("title") or "",
                item.get("text") or "",
                " ".join(item.get("topics") or []),
            ]
        )
        blob_lower = blob.lower()

        score = 0.0
        if topic_overlap:
            score += 6.0 * len(topic_overlap)
        elif syn_topic_overlap:
            score += 4.5 * len(syn_topic_overlap)

        if norm_article and norm_article in item_art:
            score += 15.0
        if statute and statute in item_statute and not needle and not topics and not norm_article:
            score += 2.0

        if norm_needle:
            if norm_needle in item_art:
                score += 18.0
            if norm_needle.lower() in (item.get("title") or "").lower():
                score += 12.0
            if norm_needle.lower() in blob_lower:
                score += 10.0

            for part in raw_terms:
                if part in item_art:
                    score += 14.0
                if part.lower() in (item.get("title") or "").lower():
                    score += 7.0
                if part.lower() in blob_lower:
                    score += 4.0

            for syn in syn_extras:
                if syn in item_art:
                    score += 11.0
                elif syn.lower() in blob_lower:
                    score += 3.5

            tf_map = idx["tfs"][i]
            dl = idx["lens"][i]
            bm25 = 0.0
            for tok in set(query_tokens):
                tf = tf_map.get(tok, 0)
                if not tf:
                    continue
                df_val = idx["df"].get(tok, 1)
                idf = math.log(1.0 + (n_docs - df_val + 0.5) / (df_val + 0.5))
                bm25 += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avgdl))
            for tok in set(syn_tokens):
                tf = tf_map.get(tok, 0)
                if not tf:
                    continue
                df_val = idx["df"].get(tok, 1)
                idf = math.log(1.0 + (n_docs - df_val + 0.5) / (df_val + 0.5))
                bm25 += 0.45 * idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avgdl))
            score += bm25

        if score <= 0.0:
            if norm_article or statute:
                score = 1.0
            else:
                continue

        scored.append((score, item))

    scored.sort(key=lambda pair: (-pair[0], pair[1].get("id") or ""))
    return [dict(item) for _, item in scored[: max(1, limit)]]
