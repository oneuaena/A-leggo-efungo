"""Extract text from supported documents and common image uploads."""

from __future__ import annotations

import csv
import io
import multiprocessing
import re
import threading
import time
import zipfile
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path

from app.services.offline_asr import SUFFIXES as ASR_SUFFIXES, transcribe

SUPPORTED_EXTENSIONS = (
    ".md",
    ".txt",
    ".pdf",
    ".docx",
    ".xlsx",
    ".csv",
    ".tsv",
    ".json",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".webp",
    ".bmp",
    ".heic",
    ".heif",
    *ASR_SUFFIXES,
)


class ParseFailed(Exception):
    pass


class FileResourceLimitExceeded(ParseFailed):
    """An upload exceeds a bounded decompression resource limit."""


MAX_ZIP_ENTRIES = 2048
MAX_ZIP_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_PDF_EXTRACTED_CHARS = 500_000
MAX_OCR_PDF_PAGES = 30
MAX_OCR_IMAGE_PIXELS = 20_000_000
MAX_OCR_IMAGE_FRAMES = 20
MAX_OCR_SECONDS = 120
MIN_SEARCHABLE_PAGE_CHARS = 100
_OCR_LOCK = threading.Lock()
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
    if suffix in ASR_SUFFIXES:
        return transcribe(suffix, data)
    if suffix == ".pdf":
        return _read_pdf(data)
    if suffix in {
        ".png",
        ".jpg",
        ".jpeg",
        ".tif",
        ".tiff",
        ".webp",
        ".bmp",
        ".heic",
        ".heif",
    }:
        return _read_image(suffix, data)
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
            f"暂不支持 {suffix} 格式，请上传 Markdown、文本、PDF、Word、Excel、CSV、TSV 或常见图片文件。"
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

        page_texts: list[str] = []
        ocr_pages: list[int] = []
        extracted_chars = 0
        for page_number, page in enumerate(pages):
            page_text = page.extract_text() or ""
            page_texts.append(page_text)
            compact_text = re.sub(r"\s+", "", page_text)
            if len(compact_text) < MIN_SEARCHABLE_PAGE_CHARS:
                ocr_pages.append(page_number)
            next_count = extracted_chars + len(page_text)
            if next_count > MAX_PDF_EXTRACTED_CHARS:
                raise ParseFailed(
                    f"PDF 提取文本超过 {MAX_PDF_EXTRACTED_CHARS:,} 字符上限。"
                    "请拆分文件，或提供可检索文本。"
                )
            extracted_chars = next_count
    except ParseFailed:
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the user as a parse failure
        raise ParseFailed(f"PDF 无法解析：{exc}") from exc

    if len(ocr_pages) > MAX_OCR_PDF_PAGES:
        raise FileResourceLimitExceeded(
            f"本 PDF 有 {len(ocr_pages)} 页需要 OCR，单份文件最多 OCR {MAX_OCR_PDF_PAGES} 页。"
            "请拆分扫描件后再上传。"
        )
    if ocr_pages:
        ocr_results = _run_offline_ocr(data, "pdf", ocr_pages)
        for page_number in ocr_pages:
            page_result = ocr_results.get(page_number, {})
            recognized = str(page_result.get("text") or "").strip()
            if recognized:
                existing = page_texts[page_number].strip()
                if existing:
                    page_texts[page_number] = existing + "\n\n" + recognized
                else:
                    page_texts[page_number] = recognized
                page_texts[page_number] += "\n\n" + _ocr_source_note(page_number, "页", page_result)

    text = "\n\n".join(item for item in page_texts if item.strip()).strip()
    if not text:
        raise ParseFailed("PDF 没有抽出可检索文字，OCR 也未识别到内容。请确认扫描件清晰并重新上传。")
    if len(text) > MAX_PDF_EXTRACTED_CHARS:
        raise FileResourceLimitExceeded(
            f"PDF 提取与 OCR 文本超过 {MAX_PDF_EXTRACTED_CHARS:,} 字符上限，请拆分文件。"
        )
    return text


def _read_image(suffix: str, data: bytes) -> str:
    try:
        from PIL import Image

        if suffix in {".heic", ".heif"}:
            from pillow_heif import register_heif_opener

            register_heif_opener()
        with Image.open(BytesIO(data)) as image:
            frame_count = int(getattr(image, "n_frames", 1) or 1)
            width, height = image.size
    except ImportError as exc:
        if suffix in {".heic", ".heif"}:
            raise ParseFailed(
                "当前环境未安装 HEIC/HEIF 解码器。请在支持的平台重新运行启动脚本，"
                "或先将图片转换为 JPEG/PNG。"
            ) from exc
        raise ParseFailed(
            "图片 OCR 依赖未安装。请重新运行 start.sh / start.bat 安装后端依赖。"
        ) from exc
    except Exception as exc:  # noqa: BLE001 — surfaced as a readable parse error
        raise ParseFailed(f"图片无法读取：{suffix}，请确认文件格式正确且没有损坏。") from exc
    if width <= 0 or height <= 0 or width * height > MAX_OCR_IMAGE_PIXELS:
        raise FileResourceLimitExceeded(
            f"图片尺寸超过本机 OCR 上限（{MAX_OCR_IMAGE_PIXELS // 1_000_000} 百万像素），请缩小后重试。"
        )
    if frame_count > MAX_OCR_IMAGE_FRAMES:
        raise FileResourceLimitExceeded(
            f"多页图片最多处理 {MAX_OCR_IMAGE_FRAMES} 帧，请拆分文件后再上传。"
        )
    results = _run_offline_ocr(data, "image", list(range(frame_count)))
    pages = []
    for frame_number, result in sorted(results.items()):
        recognized = str(result.get("text") or "").strip()
        if recognized:
            pages.append((frame_number, recognized, result))
    if not pages:
        raise ParseFailed("本机 OCR 没有识别到图片文字。请上传更清晰的原图或手动录入文字。")
    text = "\n\n".join(
        f"{page}\n\n{_ocr_source_note(frame_number, '帧', result)}"
        for frame_number, page, result in pages
    )
    if len(text) > MAX_PDF_EXTRACTED_CHARS:
        raise FileResourceLimitExceeded(
            f"图片 OCR 文本超过 {MAX_PDF_EXTRACTED_CHARS:,} 字符上限。"
        )
    return text


def _rapidocr_text(ocr, image_array) -> tuple[str, float | None, int]:
    result, _elapsed = ocr(image_array)
    if not result:
        return "", None, 0
    lines: list[str] = []
    confidence_scores: list[float] = []
    low_confidence_lines = 0
    for item in result:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        line = str(item[1] or "").strip()
        if line:
            lines.append(line)
            if len(item) > 2:
                try:
                    score = float(item[2])
                except (TypeError, ValueError):
                    continue
                if 0 <= score <= 1:
                    confidence_scores.append(score)
                    if score < 0.6:
                        low_confidence_lines += 1
    average_confidence = (
        sum(confidence_scores) / len(confidence_scores) if confidence_scores else None
    )
    return "\n".join(lines), average_confidence, low_confidence_lines


def _ocr_source_note(page_number: int, unit: str, result: dict[str, object]) -> str:
    confidence = result.get("average_confidence")
    note = ""
    if isinstance(confidence, (int, float)):
        note += f"；行平均置信度约 {confidence:.0%}"
    low_confidence_lines = result.get("low_confidence_lines")
    if isinstance(low_confidence_lines, int) and low_confidence_lines > 0:
        note += f"；{low_confidence_lines} 行置信度低于 60%"
    return (
        f"[第 {page_number + 1} {unit}由本机 OCR 识别{note}；"
        "识别分数仅供参考，引用前请对照原件核验。]"
    )


def _offline_ocr_worker(connection, data: bytes, file_kind: str, page_indexes: list[int]) -> None:
    """OCR in a killable process so malformed images cannot hold the API forever."""
    try:
        import numpy as np
        from PIL import Image, ImageOps
        from rapidocr_onnxruntime import RapidOCR

        try:
            from pillow_heif import register_heif_opener

            register_heif_opener()
        except ImportError:
            pass

        if file_kind == "pdf":
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(data)
            ocr = RapidOCR()
            results: dict[int, dict[str, object]] = {}
            total_chars = 0
            try:
                for page_number in page_indexes:
                    page = document[page_number]
                    try:
                        width, height = page.get_size()
                        if width <= 0 or height <= 0:
                            results[page_number] = {
                                "text": "",
                                "average_confidence": None,
                                "low_confidence_lines": 0,
                            }
                            continue
                        max_scale = min(180 / 72, (MAX_OCR_IMAGE_PIXELS / (width * height)) ** 0.5)
                        bitmap = page.render(scale=max(0.25, max_scale))
                        try:
                            image = bitmap.to_pil().convert("RGB")
                            image_array = np.asarray(image)
                            if image_array.shape[0] * image_array.shape[1] > MAX_OCR_IMAGE_PIXELS:
                                raise ValueError("渲染图片超过像素上限")
                            text, average_confidence, low_confidence_lines = _rapidocr_text(ocr, image_array)
                        finally:
                            bitmap.close()
                    finally:
                        page.close()
                    total_chars += len(text)
                    if total_chars > MAX_PDF_EXTRACTED_CHARS:
                        raise ValueError("OCR 文本超过字符上限")
                    results[page_number] = {
                        "text": text,
                        "average_confidence": average_confidence,
                        "low_confidence_lines": low_confidence_lines,
                    }
                connection.send({"ok": True, "results": results})
            finally:
                document.close()
        elif file_kind == "image":
            ocr = RapidOCR()
            results = {}
            total_chars = 0
            with Image.open(BytesIO(data)) as source:
                for frame_number in page_indexes:
                    source.seek(frame_number)
                    frame = ImageOps.exif_transpose(source.copy()).convert("RGB")
                    if frame.width * frame.height > MAX_OCR_IMAGE_PIXELS:
                        raise ValueError("图片超过像素上限")
                    text, average_confidence, low_confidence_lines = _rapidocr_text(ocr, np.asarray(frame))
                    total_chars += len(text)
                    if total_chars > MAX_PDF_EXTRACTED_CHARS:
                        raise ValueError("OCR 文本超过字符上限")
                    results[frame_number] = {
                        "text": text,
                        "average_confidence": average_confidence,
                        "low_confidence_lines": low_confidence_lines,
                    }
            connection.send({"ok": True, "results": results})
        else:
            connection.send({"ok": False, "error": "不支持的 OCR 输入类型"})
    except ImportError:
        connection.send({
            "ok": False,
            "error": "离线 OCR 组件未安装或加载失败，请重新运行 start.sh / start.bat 安装后端依赖。",
        })
    except Exception as exc:  # noqa: BLE001 — do not include document contents in errors
        connection.send({"ok": False, "error": f"离线 OCR 失败（{type(exc).__name__}）。请换用清晰原件或手动录入。"})
    finally:
        connection.close()


def _run_offline_ocr(
    data: bytes, file_kind: str, page_indexes: list[int]
) -> dict[int, dict[str, object]]:
    if not page_indexes:
        return {}
    if not _OCR_LOCK.acquire(blocking=False):
        raise ParseFailed("本机正在处理另一份扫描件。请等待当前 OCR 完成后重试。")
    parent_connection = None
    child_connection = None
    process = None
    try:
        context = multiprocessing.get_context("spawn")
        parent_connection, child_connection = context.Pipe(duplex=False)
        process = context.Process(
            target=_offline_ocr_worker,
            args=(child_connection, data, file_kind, page_indexes),
            daemon=True,
        )
        started_at = time.monotonic()
        process.start()
        child_connection.close()
        if not parent_connection.poll(MAX_OCR_SECONDS):
            process.terminate()
            process.join(timeout=2)
            raise FileResourceLimitExceeded(
                f"本机 OCR 超过 {MAX_OCR_SECONDS} 秒时间上限，已停止。请拆分文件或提高扫描清晰度后重试。"
            )
        payload = parent_connection.recv()
        process.join(timeout=max(0, MAX_OCR_SECONDS - (time.monotonic() - started_at)))
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
        if not payload.get("ok"):
            raise ParseFailed(str(payload.get("error") or "离线 OCR 失败"))
        return {
            int(key): value
            for key, value in (payload.get("results") or {}).items()
            if isinstance(value, dict)
        }
    except ParseFailed:
        raise
    except Exception as exc:  # noqa: BLE001 — startup/IPC errors must stay user-readable
        raise ParseFailed("无法启动本机 OCR 进程，请关闭占用程序后重试。") from exc
    finally:
        if process is not None and process.is_alive():
            process.terminate()
            process.join(timeout=2)
        if parent_connection is not None:
            parent_connection.close()
        if child_connection is not None:
            child_connection.close()
        _OCR_LOCK.release()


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
