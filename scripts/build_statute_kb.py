#!/usr/bin/env python3
"""Rebuild the national statute indexes from the pinned NPC DOCX records."""

import argparse
import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen
from xml.etree import ElementTree

BASE = "https://flk.npc.gov.cn"
API = BASE + "/law-search"
DATA = Path(__file__).resolve().parents[1] / "backend" / "data"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
NUM = "零一二三四五六七八九十百千"
ARTICLE = re.compile(rf"^(第([{NUM}]+)条(?:之([{NUM}]+))?)\s+(.+)$")
HEADING = re.compile(rf"^(第[{NUM}]+)(分编|编|章|节)\s*(.*)$")
HEADING_KEYS = {"编": "part", "分编": "subpart", "章": "chapter", "节": "section"}
GROUPS = {
    "admin_law_kb": ("行政争议", [
        ("admin-reconsideration", "行政复议法", "ff8081818a21e6c3018a508d491a0c98", 90),
        ("admin-litigation", "行政诉讼法", "2c909fdd678bf17901678bf858550a0f", 103),
        ("admin-penalty", "行政处罚法", "ff8080817703add20177373df6a43e33", 86),
        ("admin-license", "行政许可法", "ff8080816f135f46016f216bf96b1ae6", 83),
        ("admin-coercion", "行政强制法", "2c909fdd678bf17901678bf72f7a0613", 71),
        ("admin-reconsideration-reg", "行政复议法实施条例", "ff8081819dfcb526019e0ac7ce234ece", 77),
        ("state-compensation", "国家赔偿法", "2c909fdd678bf17901678bf74c26069f", 42),
    ]),
    "civil_law_kb": ("民商事", [
        ("civil-code", "民法典", "ff808081729d1efe01729d50b5c500bf", 1260),
        ("civil-proc", "民事诉讼法", "ff8081818a21dc13018b425303b7086d", 306),
    ]),
    "criminal_law_kb": ("刑事", [
        ("criminal-law", "刑法", "ff808181796a636a0179822a19640c92", 505),
        ("criminal-proc", "刑事诉讼法", "ff8080816f135f46016f1d1b81b01351", 308),
    ]),
    "social_security_law_kb": ("社会保障", [
        ("social-ins", "社会保险法", "ff8080816f135f46016f210989b9179a", 98),
    ]),
    "corporate_law_kb": ("公司法务", [
        ("company-law", "公司法", "ff8081818c9108eb018cb6922f750c07", 266),
    ]),
    "ip_law_kb": ("知识产权", [
        ("copyright-law", "著作权法", "ff808081752b7d430175e4766bab1557", 67),
        ("patent-law", "专利法", "ff808081752b7d430175e4651cbd1547", 82),
        ("trademark-law", "商标法", "ff8080816f135f46016f217645451b35", 73),
    ]),
}
AMENDMENT = ("criminal-amendment-12", "刑法修正案（十二）", "ff8081818c3ce31f018cb6a6bc412f55")


def read_url(url):
    with urlopen(url, timeout=45) as response:
        return response.read()


def source(cache, slug, short_title, identifier):
    record = cache / f"{slug}.json"
    document = cache / f"{slug}.docx"
    if not record.exists() or not document.exists():
        meta = json.loads(read_url(f"{API}/search/flfgDetails?bbbs={identifier}"))["data"]
        params = urlencode({"bbbs": identifier, "format": "docx", "fileId": ""})
        url = json.loads(read_url(f"{API}/download/pc?{params}"))["data"]["url"]
        target = urlsplit(url)
        if target.scheme != "https" or target.hostname != "flkoss.obs-bj2.cucloud.cn":
            raise ValueError("Unexpected NPC document download origin")
        try:
            document.write_bytes(read_url(url))
        except OSError:
            raise RuntimeError(f"Unable to download NPC document {slug}") from None
        record.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    meta = json.loads(record.read_text(encoding="utf-8"))
    title = "中华人民共和国" + short_title
    if meta["bbbs"] != identifier or meta["title"] != title or meta["sxx"] != 3:
        raise ValueError(f"Unexpected NPC record for {slug}")
    if not meta["gbrq"] or not meta["sxrq"]:
        raise ValueError(f"Missing NPC version information for {slug}")
    with zipfile.ZipFile(io.BytesIO(document.read_bytes())) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    paragraphs = [
        "".join(node.text or "" for node in paragraph.iter(W + "t")).strip()
        for paragraph in root.iter(W + "p")
    ]
    return meta, [paragraph for paragraph in paragraphs if paragraph]


def citation_metadata(meta):
    return {
        "source_url": f"{BASE}/detail?id={meta['bbbs']}",
        "version_date": meta["gbrq"],
        "effective_date": meta["sxrq"],
    }


def number(label):
    total = digit = 0
    for char in label:
        if char in NUM[:10]:
            digit = NUM.index(char)
        else:
            total += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = 0
    return total + digit


def articles(meta, paragraphs, slug, expected_count):
    hierarchy = dict.fromkeys(HEADING_KEYS.values(), "")
    rows = []
    current = None
    sequence = (0, 0)
    for paragraph in paragraphs:
        match = ARTICLE.match(paragraph)
        heading = HEADING.match(paragraph)
        if match:
            label, base, suffix, body = match.groups()
            position = (number(base), number(suffix) if suffix else 0)
            expected = (sequence[0], sequence[1] + 1) if suffix else (sequence[0] + 1, 0)
            if position != expected:
                raise ValueError(f"{slug}: unexpected article order at {label}")
            sequence = position
            current = {
                "id": f"{slug}-{position[0]}" + (f"-{position[1]}" if suffix else ""),
                "statute": meta["title"],
                "article": label,
                "title": (hierarchy["section"] or hierarchy["chapter"] or meta["title"].removeprefix("中华人民共和国")) + " · " + label,
                "text": body,
                "topics": [slug, *(name for name in hierarchy.values() if name)],
                **citation_metadata(meta),
                "jurisdiction": "CN",
                "needs_verification": False,
                "official_status": "effective",
                **hierarchy,
                "applicability": {"conditions": "全国性法规。个案适用、历史版本、特别规定与地方规则须另行核对。"},
            }
            rows.append(current)
        elif heading:
            ordinal, level, title = heading.groups()
            key = HEADING_KEYS[level]
            keys = list(hierarchy)
            for child in keys[keys.index(key):]:
                hierarchy[child] = ""
            hierarchy[key] = re.sub(r"\s+", "", ordinal + level + title)
            current = None
        elif current is not None:
            current["text"] += "\n" + paragraph
    if len(rows) != expected_count:
        raise ValueError(f"{slug}: expected {expected_count} articles, got {len(rows)}")
    return rows


def apply_criminal_amendment(rows, meta, paragraphs):
    changes = {}
    for para in paragraphs:
        lead = re.match(rf"^[一二三四五六七]、.*?刑法(第[{NUM}]+条).*?：“(.*)$", para)
        if lead:
            label, body = lead.groups()
            changes[label] = [body.removesuffix("”")]
        elif para.startswith("“"):
            changes[label].append(para[1:].removesuffix("”"))
    replacements = {165, 166, 169, 387, 390, 391, 393}
    expected = {row["article"] for row in rows if int(row["id"].removeprefix("criminal-law-").split("-")[0]) in replacements
                and row["id"].count("-") == 2}
    if changes.keys() != expected:
        raise ValueError("Amendment XII article set differs from the reviewed version")
    for row in rows:
        if row["article"] not in changes:
            continue
        amended = changes[row["article"]]
        if row["article"] in {"第三百八十七条", "第三百九十一条"}:
            amended = amended + row["text"].split("\n")[1:]
        row.update(text="\n".join(amended), base_source_url=row["source_url"], **citation_metadata(meta))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True, help="Directory for downloaded official metadata and DOCX files")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    for filename, (title, specs) in GROUPS.items():
        rows, compiled_from = [], []
        for slug, short_title, identifier, count in specs:
            meta, paragraphs = source(args.cache, slug, short_title, identifier)
            parsed = articles(meta, paragraphs, slug, count)
            if slug == "criminal-law":
                amendment, amendment_paragraphs = source(args.cache, *AMENDMENT)
                apply_criminal_amendment(parsed, amendment, amendment_paragraphs)
                compiled_from.append(amendment["title"])
            compiled_from.append(meta["title"])
            rows.extend(parsed)
        payload = {
            "name": title + "全国法规",
            "compiled_from": compiled_from,
            "note": "条文来自国家法律法规数据库官方 DOCX。收录范围以所列法规为限，未覆盖全部特别法、司法解释、历史版本和地方规则。",
            "articles": rows,
        }
        (DATA / f"{filename}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(filename, len(rows))


if __name__ == "__main__":
    main()
