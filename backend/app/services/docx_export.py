"""Pure-Python OOXML Word (.docx) generator for verified legal deliverables."""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from app.services.validation import DISCLAIMER

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
  <Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>
</Types>
"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>
</Relationships>
"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:eastAsia="SimSun" w:hAnsi="Calibri"/>
        <w:sz w:val="21"/>
        <w:szCs w:val="21"/>
        <w:color w:val="1C2430"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr>
        <w:spacing w:after="100" w:line="320" w:lineRule="auto"/>
      </w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="240" w:after="120"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="SimHei" w:hAnsi="Calibri"/><w:b/><w:color w:val="1F3A5F"/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="180" w:after="80"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="SimHei" w:hAnsi="Calibri"/><w:b/><w:color w:val="1F3A5F"/><w:sz w:val="26"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:spacing w:before="140" w:after="60"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="SimHei" w:hAnsi="Calibri"/><w:b/><w:color w:val="334155"/><w:sz w:val="23"/></w:rPr>
  </w:style>
</w:styles>
"""


def _clean_xml_text(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text or "")


def _runs_xml(text: str, *, default_bold: bool = False, color: str | None = None, size: int | None = None) -> str:
    clean = _clean_xml_text(text)
    tokens = re.split(r"(\*\*[^*]+\*\*|\[待核验[^\]]*\])", clean)
    out: list[str] = []
    for tok in tokens:
        if not tok:
            continue
        bold = default_bold
        run_color = color
        val = tok
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            bold = True
            val = tok[2:-2]
        elif tok.startswith("[待核验"):
            bold = True
            run_color = "B45309"
        rpr_parts: list[str] = []
        if bold:
            rpr_parts.append("<w:b/>")
        if run_color:
            rpr_parts.append(f'<w:color w:val="{run_color}"/>')
        if size:
            rpr_parts.append(f'<w:sz w:val="{size}"/>')
        rpr = f"<w:rPr>{''.join(rpr_parts)}</w:rPr>" if rpr_parts else ""
        out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{escape(val)}</w:t></w:r>')
    return "".join(out) or '<w:r><w:t xml:space="preserve"></w:t></w:r>'


def _paragraph_xml(
    text: str,
    *,
    style: str | None = None,
    bold: bool = False,
    color: str | None = None,
    size: int | None = None,
    blockquote: bool = False,
    indent_left: int = 0,
) -> str:
    ppr_parts: list[str] = []
    if style:
        ppr_parts.append(f'<w:pStyle w:val="{style}"/>')
    if blockquote:
        ppr_parts.append('<w:pBdr><w:left w:val="single" w:sz="12" w:space="8" w:color="94A3B8"/></w:pBdr>')
        ppr_parts.append('<w:shd w:val="clear" w:color="auto" w:fill="F8FAFC"/>')
        ppr_parts.append('<w:ind w:left="360"/>')
    elif indent_left:
        ppr_parts.append(f'<w:ind w:left="{indent_left}"/>')
    ppr = f"<w:pPr>{''.join(ppr_parts)}</w:pPr>" if ppr_parts else ""
    return f"<w:p>{ppr}{_runs_xml(text, default_bold=bold, color=color, size=size)}</w:p>"


def _table_xml(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    cols = max(len(r) for r in rows)
    tbl_pr = (
        '<w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        '</w:tblBorders></w:tblPr>'
    )
    trs: list[str] = []
    for r_idx, row in enumerate(rows):
        padded = row + [""] * (cols - len(row))
        tcs: list[str] = []
        for cell in padded:
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/>' if r_idx == 0 else ""
            tc_pr = f"<w:tcPr>{shd}</w:tcPr>" if shd else ""
            tcs.append(f"<w:tc>{tc_pr}{_paragraph_xml(cell, bold=(r_idx == 0), size=19)}</w:tc>")
        trs.append(f"<w:tr>{''.join(tcs)}</w:tr>")
    return f"<w:tbl>{tbl_pr}{''.join(trs)}</w:tbl>"


def _is_table_sep(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and bool(re.fullmatch(r"[\|\s:\-]+", stripped))


def _parse_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip().replace("\\|", "|") for cell in stripped.split("|")]


def markdown_to_docx_bytes(title: str, markdown_text: str, disclaimer: str = DISCLAIMER) -> bytes:
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    body_parts: list[str] = []
    if title.strip() and not any(line.strip().startswith("# ") for line in lines[:5]):
        body_parts.append(_paragraph_xml(title.strip(), style="Heading1"))

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("|"):
            table_rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                if not _is_table_sep(lines[i]):
                    table_rows.append(_parse_table_row(lines[i]))
                i += 1
            if table_rows:
                body_parts.append(_table_xml(table_rows))
            continue
        if stripped.startswith("### "):
            body_parts.append(_paragraph_xml(stripped[4:].strip(), style="Heading3"))
        elif stripped.startswith("## "):
            body_parts.append(_paragraph_xml(stripped[3:].strip(), style="Heading2"))
        elif stripped.startswith("# "):
            body_parts.append(_paragraph_xml(stripped[2:].strip(), style="Heading1"))
        elif stripped.startswith("> "):
            body_parts.append(_paragraph_xml(stripped[2:].strip(), blockquote=True, color="334155"))
        elif stripped.startswith(("- ", "* ")):
            body_parts.append(_paragraph_xml("• " + stripped[2:].strip(), indent_left=240))
        elif stripped == disclaimer:
            body_parts.append(_paragraph_xml(stripped, bold=True, color="92400E", size=19))
        else:
            body_parts.append(_paragraph_xml(stripped))
        i += 1

    header_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"{_paragraph_xml('A-leggo Efango · ' + _clean_xml_text(disclaimer), color='64748B', size=16)}"
        "</w:hdr>"
    )
    footer_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"{_paragraph_xml(_clean_xml_text(disclaimer) + ' · Justice belongs to everyone.', color='64748B', size=16)}"
        "</w:ftr>"
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<w:body>"
        + "".join(body_parts)
        + '<w:sectPr>'
        '<w:headerReference w:type="default" r:id="rId2"/>'
        '<w:footerReference w:type="default" r:id="rId3"/>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
        "</w:sectPr>"
        "</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("_rels/.rels", _ROOT_RELS)
        zf.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        zf.writestr("word/styles.xml", _STYLES_XML)
        zf.writestr("word/header1.xml", header_xml)
        zf.writestr("word/footer1.xml", footer_xml)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()
