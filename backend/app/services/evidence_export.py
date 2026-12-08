"""Printable dossiers from evidence originals and clearly marked extracts."""

from __future__ import annotations

import io
import re
from pathlib import Path

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter, Transformation
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from sqlmodel import Session

from app.config import BACKEND_ROOT, PROJECT_ROOT
from app.models import Case, Evidence
from app.services.delivery import DISCLAIMER
from app.services.files import MAX_OCR_IMAGE_PIXELS, ParseFailed
from app.services.litigation import ordered_evidence

_FONT = "STSong-Light"
pdfmetrics.registerFont(UnicodeCIDFont(_FONT))
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff", ".tif"}
_MAX_DOSSIER_PAGES = 500
_MAX_DOSSIER_INPUT_BYTES = 100 * 1024 * 1024
_MAX_DOSSIER_TEXT_CHARS = 500_000


def evidence_original(row: Evidence) -> Path | None:
    if not row.storage_path:
        return None
    try:
        original = Path(row.storage_path).resolve(strict=True)
    except OSError:
        return None
    uploads = (BACKEND_ROOT / "data" / "uploads" / row.case_id).resolve()
    demos = (PROJECT_ROOT / "demo_data").resolve()
    if original.is_file() and (uploads in original.parents or demos in original.parents):
        return original
    return None


def _clean(value: str) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", value)


def _lines(text: str, width: float, size: float) -> list[str]:
    lines = []
    for paragraph in _clean(text).splitlines():
        # CJK paragraphs often have no whitespace. Measure lines in glyph units.
        for offset in range(0, max(1, len(paragraph)), 42):
            lines.extend(simpleSplit(paragraph[offset:offset + 42], _FONT, size, width) or [""])
    return lines


def _text_pages(title: str, body: str) -> PdfReader:
    stream = io.BytesIO()
    page = canvas.Canvas(stream, pagesize=A4)
    width, height = A4
    lines = _lines(body, width - 104, 11)
    for offset in range(0, max(1, len(lines)), 39):
        page.setFont(_FONT, 20)
        page.drawString(52, height - 72, _clean(title)[:46])
        page.setFont(_FONT, 11)
        for index, line in enumerate(lines[offset:offset + 39]):
            page.drawString(52, height - 120 - 17 * index, line)
        page.showPage()
    page.save()
    return PdfReader(io.BytesIO(stream.getvalue()))


def _image_pages(path: Path) -> PdfReader:
    stream = io.BytesIO()
    page = canvas.Canvas(stream, pagesize=A4)
    width, height = A4
    with Image.open(path) as image:
        for index in range(image.n_frames):
            if index >= 20 or image.width * image.height > MAX_OCR_IMAGE_PIXELS:
                raise ParseFailed("图片页数或像素超过卷宗上限")
            image.seek(index)
            rendered = ImageOps.exif_transpose(image).convert("RGB")
            page.drawImage(ImageReader(rendered), 36, 44, width - 72, height - 88, preserveAspectRatio=True, anchor="c")
            page.showPage()
    page.save()
    return PdfReader(io.BytesIO(stream.getvalue()))


def _append(writer: PdfWriter, reader: PdfReader) -> None:
    if len(writer.pages) + len(reader.pages) > _MAX_DOSSIER_PAGES:
        raise ParseFailed("PDF 卷宗超过 500 页上限")
    for page in reader.pages:
        writer.add_page(page, excluded_keys=["/Annots", "/AA"])


def _number(page, number: int, total: int) -> None:
    page.transfer_rotation_to_content()
    width, height = float(page.cropbox.width), float(page.cropbox.height)
    if not (1 <= width <= 20_000 and 1 <= height <= 20_000):
        raise ParseFailed("原始 PDF 页面尺寸无效")
    stamp = io.BytesIO()
    marks = canvas.Canvas(stamp, pagesize=(width, height))
    marks.setFont("Helvetica", 9)
    marks.drawRightString(width - 16, 12, f"{number:03d} / {total:03d}")
    marks.save()
    offset = Transformation().translate(float(page.cropbox.left), float(page.cropbox.bottom))
    page.merge_transformed_page(PdfReader(stamp).pages[0], offset)


def build_pdf_dossier(session: Session, case: Case) -> bytes:
    rows = ordered_evidence(session, case.id)
    if not rows:
        raise ParseFailed("暂无可编排的案卷证据")
    if len(rows) > 200:
        raise ParseFailed("单个卷宗最多收录 200 份材料")
    appendix = PdfWriter()
    index = []
    input_bytes = 0
    text_chars = 0
    for number, row in enumerate(rows, 1):
        original = evidence_original(row)
        if original is not None:
            input_bytes += original.stat().st_size
        if input_bytes > _MAX_DOSSIER_INPUT_BYTES:
            raise ParseFailed("卷宗原件总量超过 100 MiB")
        label = f"证据 {number:03d}  {row.filename}"
        first = len(appendix.pages)
        review = row.probative_review or {}
        section = [
            row.filename, f"案卷证据编号 {row.id}", f"材料类型 {row.document_role}",
            f"真实性 {review.get('authenticity_risk') or '[待核验]'}",
            f"合法性 {review.get('legality_risk') or '[待核验]'}",
            f"关联性 {review.get('relevance') or '[待核验]'}",
            f"原始载体状态 {review.get('original_status') or '[待核验]'}",
        ]
        suffix = original.suffix.lower() if original else ""
        if suffix == ".pdf":
            try:
                reader = PdfReader(io.BytesIO(original.read_bytes()))
                if reader.is_encrypted or not reader.pages:
                    raise ParseFailed("加密或空 PDF")
                _append(appendix, _text_pages(label, "\n".join(section)))
                _append(appendix, reader)
            except Exception as exc:
                raise ParseFailed(f"无法合订《{row.filename}》，请单独下载原件并核验") from exc
        elif suffix in _IMAGE_SUFFIXES:
            try:
                _append(appendix, _text_pages(label, "\n".join(section)))
                _append(appendix, _image_pages(original))
            except (OSError, ValueError) as exc:
                raise ParseFailed(f"无法合订《{row.filename}》，请单独下载原件并核验") from exc
        else:
            extracted = row.raw_text or ""
            text_chars += len(extracted)
            if text_chars > _MAX_DOSSIER_TEXT_CHARS:
                raise ParseFailed("卷宗累计提取文本超过 500,000 字符")
            note = "以下为提取文本或转写，须对照原始载体。" if extracted else "此材料无可检索文本，请在案卷中查看原件。"
            _append(appendix, _text_pages(label, "\n".join([*section, "", note, extracted])))
        index.append((number, row.filename, first))
    cover = _text_pages("案卷证据合订本", f"{DISCLAIMER}\n\n{case.title}\n卷内材料 {len(rows)} 份")
    placeholder = "\n".join(f"{number:03d}  {name[:31]}  ·  第 000 页" for number, name, _ in index)
    index_pages = len(_text_pages("证据目录", placeholder).pages)
    preceding = len(cover.pages) + index_pages
    directory = _text_pages("证据目录", "\n".join(
        f"{number:03d}  {name[:31]}  ·  第 {start + preceding + 1:03d} 页" for number, name, start in index
    ))
    writer = PdfWriter()
    _append(writer, cover)
    _append(writer, directory)
    _append(writer, appendix)
    for number, page in enumerate(writer.pages, 1):
        _number(page, number, len(writer.pages))
    for number, name, start in index:
        writer.add_outline_item(f"{number:03d} {name}", start + preceding)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()
