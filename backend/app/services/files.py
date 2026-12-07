"""Read uploads (.md, .txt, .pdf, .docx, .xlsx, .csv, .tsv, .json) without external bloat."""

from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path

SUPPORTED_EXTENSIONS = (".md", ".txt", ".pdf", ".docx", ".xlsx", ".csv", ".tsv", ".json")


class ParseFailed(Exception):
    pass


class FileResourceLimitExceeded(ParseFailed):
    """An upload exceeds a bounded decompression resource limit."""


MAX_ZIP_ENTRIES = 2048
MAX_ZIP_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_PDF_EXTRACTED_CHARS = 500_000
_ZIP_READ_CHUNK_BYTES = 64 * 1024


class _ZipReadBudget:
    """Validate Office ZIP containers and bound actual bytes read from members."""

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.archive = archive
        self.bytes_read = 0
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise FileResourceLimitExceeded(
                f"压缩包文件数超过 {MAX_ZIP_ENTRIES} 项限制。"
            )
        total_uncompressed = 0
        for entry in entries:
            if entry.file_size < 0:
                raise ParseFailed("压缩包包含无效的解压大小信息。")
            total_uncompressed += entry.file_size
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise FileResourceLimitExceeded(
                    "压缩包解压后总大小超过 64MB 限制。"
                )

    def read(self, name: str) -> bytes:
        try:
            info = self.archive.getinfo(name)
        except KeyError as exc:
            raise ParseFailed(f"压缩包缺少必要文件：{name}") from exc

        remaining_total = MAX_ZIP_UNCOMPRESSED_BYTES - self.bytes_read
        if info.file_size > remaining_total:
            raise FileResourceLimitExceeded("压缩包解压后总大小超过 64MB 限制。")

        output = bytearray()
        try:
            with self.archive.open(info) as source:
                while True:
                    remaining_total = MAX_ZIP_UNCOMPRESSED_BYTES - self.bytes_read - len(output)
                    # Read one byte beyond the remaining budget so understated ZIP
                    # metadata cannot make an oversized deflate stream pass.
                    chunk = source.read(min(_ZIP_READ_CHUNK_BYTES, remaining_total + 1))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_ZIP_UNCOMPRESSED_BYTES - self.bytes_read:
                        raise FileResourceLimitExceeded(
                            "压缩包实际解压后总大小超过 64MB 限制。"
                        )
        except FileResourceLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — converted to a readable parse error
            raise ParseFailed(f"压缩包成员无法解压：{name}") from exc

        self.bytes_read += len(output)
        return bytes(output)


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_bytes(filename: str, data: bytes) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf":
        return _read_pdf(data)
    if suffix == ".docx":
        return _read_docx(data)
    if suffix == ".xlsx":
        return _read_xlsx(data)
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(BytesIO(data)) as archive:
                _ZipReadBudget(archive)
        except FileResourceLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — surfaced as a parse failure
            raise ParseFailed(f"ZIP 压缩包无法解析：{exc}") from exc
        raise ParseFailed("暂不支持直接解析 ZIP 压缩包，请解压后逐项上传受支持的文件。")
    if suffix in {".csv", ".tsv"}:
        return _read_delimited(data, delimiter="\t" if suffix == ".tsv" else ",")
    if suffix in {".doc", ".xls"}:
        raise ParseFailed(f"暂不支持旧版二进制格式 {suffix}，请另存为 .docx / .xlsx / .pdf 或文本上传。")
    if suffix and suffix not in SUPPORTED_EXTENSIONS:
        raise ParseFailed(
            f"暂不支持 {suffix} 格式，请上传 Markdown、文本、PDF、Word、Excel、CSV 或 TSV 文件。"
        )
    text = _decode_text(data)
    if not text.strip():
        raise ParseFailed("文件内容为空。")
    return text


def _read_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data))
        pages = reader.pages
        page_count = len(pages)
        if page_count > MAX_PDF_PAGES:
            raise ParseFailed(
                f"PDF 页数超过 {MAX_PDF_PAGES} 页上限。请拆分文件，或提供可检索文本。"
            )

        parts: list[str] = []
        extracted_chars = 0
        for page in pages:
            page_text = page.extract_text() or ""
            next_count = extracted_chars + len(page_text) + (1 if parts and page_text else 0)
            if next_count > MAX_PDF_EXTRACTED_CHARS:
                raise ParseFailed(
                    f"PDF 提取文本超过 {MAX_PDF_EXTRACTED_CHARS:,} 字符上限。"
                    "请拆分文件，或提供可检索文本。"
                )
            if page_text:
                parts.append(page_text)
                extracted_chars = next_count
    except ParseFailed:
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the user as a parse failure
        raise ParseFailed(f"PDF 无法解析：{exc}") from exc
    text = "\n".join(parts).strip()
    if not text:
        raise ParseFailed("PDF 没有抽出可检索文本，请改传可复制的文本或 Markdown。")
    return text


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _read_docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            budget = _ZipReadBudget(zf)
            if "word/document.xml" not in zf.namelist():
                raise ParseFailed("Word 文档缺少正文结构（word/document.xml）。")
            xml_bytes = budget.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
    except ParseFailed:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ParseFailed(f"Word (.docx) 无法解析：{exc}") from exc

    body = None
    for elem in root:
        if _local_tag(elem.tag) == "body":
            body = elem
            break
    if body is None:
        raise ParseFailed("Word (.docx) 正文为空。")

    blocks: list[str] = []
    for child in body:
        tname = _local_tag(child.tag)
        if tname == "p":
            para_text = "".join(
                el.text or ""
                for el in child.iter()
                if _local_tag(el.tag) in {"t", "tab", "br"}
            )
            cleaned = "".join(
                (el.text or "") if _local_tag(el.tag) == "t" else ("\t" if _local_tag(el.tag) == "tab" else "\n")
                for el in child.iter()
                if _local_tag(el.tag) in {"t", "tab", "br"}
            ).strip()
            _ = para_text
            if cleaned:
                blocks.append(cleaned)
        elif tname == "tbl":
            rows_md: list[str] = []
            for tr in child:
                if _local_tag(tr.tag) != "tr":
                    continue
                cells: list[str] = []
                for tc in tr:
                    if _local_tag(tc.tag) != "tc":
                        continue
                    cell_parts: list[str] = []
                    for p in tc:
                        if _local_tag(p.tag) != "p":
                            continue
                        ptxt = "".join(
                            (el.text or "") if _local_tag(el.tag) == "t" else " "
                            for el in p.iter()
                            if _local_tag(el.tag) in {"t", "tab", "br"}
                        ).strip()
                        if ptxt:
                            cell_parts.append(ptxt)
                    cells.append(" / ".join(cell_parts).replace("|", "\\|"))
                if any(c.strip() for c in cells):
                    rows_md.append("| " + " | ".join(cells) + " |")
            if rows_md:
                blocks.append("\n".join(rows_md))

    text = "\n\n".join(blocks).strip()
    if not text:
        raise ParseFailed("Word (.docx) 没有抽出可检索文字。")
    return text


def _col_index(ref: str) -> int:
    match = re.match(r"([A-Za-z]+)", ref or "")
    if not match:
        return -1
    letters = match.group(1).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _read_xlsx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            budget = _ZipReadBudget(zf)
            names = set(zf.namelist())
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in names:
                ss_root = ET.fromstring(budget.read("xl/sharedStrings.xml"))
                for si in ss_root:
                    if _local_tag(si.tag) != "si":
                        continue
                    txt = "".join(el.text or "" for el in si.iter() if _local_tag(el.tag) == "t")
                    shared_strings.append(txt)

            rels_map: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rels_root = ET.fromstring(budget.read("xl/_rels/workbook.xml.rels"))
                for rel in rels_root:
                    rid = rel.attrib.get("Id")
                    target = rel.attrib.get("Target") or ""
                    if rid and target:
                        norm = target.lstrip("/")
                        if not norm.startswith("xl/"):
                            norm = f"xl/{norm}"
                        rels_map[rid] = norm

            sheets_meta: list[tuple[str, str]] = []
            if "xl/workbook.xml" in names:
                wb_root = ET.fromstring(budget.read("xl/workbook.xml"))
                for elem in wb_root.iter():
                    if _local_tag(elem.tag) == "sheet":
                        name = elem.attrib.get("name") or "Sheet"
                        rid = ""
                        for k, v in elem.attrib.items():
                            if _local_tag(k) == "id":
                                rid = v
                                break
                        path = rels_map.get(rid, "")
                        if path and path in names:
                            sheets_meta.append((name, path))

            if not sheets_meta:
                fallback = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                sheets_meta = [(Path(n).stem, n) for n in fallback]

            if not sheets_meta:
                raise ParseFailed("Excel (.xlsx) 未包含任何工作表。")

            sections: list[str] = []
            for sheet_name, sheet_path in sheets_meta:
                s_root = ET.fromstring(budget.read(sheet_path))
                rows: list[list[str]] = []
                max_cols = 0
                for row_el in s_root.iter():
                    if _local_tag(row_el.tag) != "row":
                        continue
                    cells_dict: dict[int, str] = {}
                    seq_col = 0
                    for cell in row_el:
                        if _local_tag(cell.tag) != "c":
                            continue
                        ref = cell.attrib.get("r") or ""
                        col_i = _col_index(ref)
                        if col_i < 0:
                            col_i = seq_col
                        seq_col = col_i + 1
                        ctype = cell.attrib.get("t") or ""
                        val_text = ""
                        v_el = None
                        is_el = None
                        for child in cell:
                            tag_name = _local_tag(child.tag)
                            if tag_name == "v":
                                v_el = child
                            elif tag_name == "is":
                                is_el = child
                        if ctype == "s" and v_el is not None and (v_el.text or "").isdigit():
                            si_idx = int(v_el.text or "0")
                            val_text = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                        elif ctype == "inlineStr" and is_el is not None:
                            val_text = "".join(el.text or "" for el in is_el.iter() if _local_tag(el.tag) == "t")
                        elif ctype in {"str", "e", "b"} and v_el is not None:
                            val_text = (v_el.text or "").strip()
                        elif v_el is not None and v_el.text is not None:
                            val_text = v_el.text.strip()
                        cells_dict[col_i] = val_text.replace("\n", " ").replace("|", "\\|").strip()
                    if any(v for v in cells_dict.values()):
                        row_width = max(cells_dict) + 1
                        max_cols = max(max_cols, row_width)
                        row_vals = [cells_dict.get(i, "") for i in range(row_width)]
                        rows.append(row_vals)
                if not rows or max_cols == 0:
                    continue
                md_lines = [f"### 工作表：{sheet_name}"]
                for r_idx, row_vals in enumerate(rows):
                    padded = row_vals + [""] * (max_cols - len(row_vals))
                    md_lines.append("| " + " | ".join(padded) + " |")
                    if r_idx == 0:
                        md_lines.append("| " + " | ".join(["---"] * max_cols) + " |")
                sections.append("\n".join(md_lines))
    except ParseFailed:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ParseFailed(f"Excel (.xlsx) 无法解析：{exc}") from exc

    text = "\n\n".join(sections).strip()
    if not text:
        raise ParseFailed("Excel (.xlsx) 没有可读数据行。")
    return text


def _read_delimited(data: bytes, delimiter: str = ",") -> str:
    raw = _decode_text(data).strip()
    if not raw:
        raise ParseFailed("表格文件为空。")
    reader = csv.reader(io.StringIO(raw), delimiter=delimiter)
    rows = [[cell.strip().replace("|", "\\|") for cell in row] for row in reader if any(c.strip() for c in row)]
    if not rows:
        raise ParseFailed("表格文件没有有效数据行。")
    width = max(len(r) for r in rows)
    lines: list[str] = []
    for idx, row in enumerate(rows):
        padded = row + [""] * (width - len(row))
        lines.append("| " + " | ".join(padded) + " |")
        if idx == 0:
            lines.append("| " + " | ".join(["---"] * width) + " |")
    return "\n".join(lines)
