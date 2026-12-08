"""Deterministic reconciliation for a single currency and explicit ledger columns."""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.services.files import ParseFailed, _ZipReadBudget

_ALIASES = {
    "date": {"date", "日期", "交易日期", "记账日期"},
    "counterparty": {"counterparty", "对手方", "交易对手", "对方户名"},
    "credit": {"credit", "收入", "收入金额", "贷方金额"},
    "debit": {"debit", "支出", "支出金额", "借方金额"},
    "currency": {"currency", "币种"},
}
_MAX_ROWS = 25_000


def _amount(raw) -> Decimal:
    if raw is None or raw == "":
        return Decimal("0.00")
    value = str(raw).strip()
    if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?", value):
        raise ValueError("金额须使用非负数和最多两位小数")
    try:
        amount = Decimal(value.replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError("金额无法解析") from exc
    if amount > Decimal("100000000000000"):
        raise ValueError("金额超出范围")
    return amount


def _table(path: Path):
    if path.suffix.lower() == ".xlsx":
        with ZipFile(path) as archive:
            _ZipReadBudget(archive)
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            if len(workbook.worksheets) != 1:
                raise ParseFailed("流水 XLSX 应仅包含一张工作表")
            sheet = workbook.worksheets[0]
            if (sheet.max_column or 0) > 64 or (sheet.max_row or 0) > _MAX_ROWS + 1:
                raise ParseFailed("流水表超出行列上限")
            yield from sheet.iter_rows(values_only=True)
        finally:
            workbook.close()
        return
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    delimiter = "\t" if "\t" in text.splitlines()[0] else ","
    yield from csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)


def reconcile(path: Path, *, start: date | None = None, end: date | None = None, counterparty: str = "") -> dict:
    if path.suffix.lower() not in {".xlsx", ".csv", ".tsv", ".txt"}:
        raise ParseFailed("流水核对支持 CSV、TSV、表格文本及 XLSX")
    if start and end and end < start:
        raise ParseFailed("结束日期早于开始日期")
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ParseFailed("流水超过 20 MiB")
    rows = _table(path)
    try:
        header = [str(cell or "").strip().casefold() for cell in next(rows)]
        mapping = {}
        for key, names in _ALIASES.items():
            found = [index for index, label in enumerate(header) if label in names]
            if len(found) != 1:
                raise ParseFailed(f"须提供唯一的 {key} 列；流水必须显式标记币种")
            mapping[key] = found[0]
        totals: dict[str, list[Decimal]] = defaultdict(lambda: [Decimal("0.00"), Decimal("0.00")])
        anomalies = []
        seen = set()
        currency = ""
        dates = []
        included = 0
        for number, row in enumerate(rows, 2):
            if number > _MAX_ROWS + 1 or len(row) > 64:
                raise ParseFailed("流水表超出行列上限")
            if not any(cell is not None and cell != "" for cell in row):
                continue
            try:
                selected = {key: row[index] if index < len(row) else None for key, index in mapping.items()}
                raw_date = selected["date"]
                when = raw_date.date() if isinstance(raw_date, datetime) else (
                    raw_date if isinstance(raw_date, date) else date.fromisoformat(str(raw_date).strip())
                )
                name = str(selected["counterparty"] or "").strip()
                code = str(selected["currency"] or "").strip().upper()
                if not code or (currency and currency != code):
                    raise ValueError("空币种或混合币种，请分别导出")
                currency = code
                credit, debit = _amount(selected["credit"]), _amount(selected["debit"])
            except (ValueError, TypeError) as exc:
                raise ParseFailed(f"流水第 {number} 行无法核对：{exc}") from exc
            if (start and when < start) or (end and when > end) or (counterparty and counterparty not in name):
                continue
            if not name or bool(credit) == bool(debit):
                anomalies.append({"row": number, "reason": "缺少对手方或收支方向异常"})
            transaction = (when, name, credit, debit)
            if transaction in seen:
                anomalies.append({"row": number, "reason": "存在重复日期、对手方及金额的记录"})
            seen.add(transaction)
            totals[name][0] += credit
            totals[name][1] += debit
            dates.append(when)
            included += 1
        return {
            "currency": currency, "rows": included,
            "start": min(dates).isoformat() if dates else None, "end": max(dates).isoformat() if dates else None,
            "credit": str(sum((values[0] for values in totals.values()), Decimal("0.00"))),
            "debit": str(sum((values[1] for values in totals.values()), Decimal("0.00"))),
            "counterparties": [{"name": name, "credit": str(values[0]), "debit": str(values[1])}
                               for name, values in sorted(totals.items())],
            "anomalies": anomalies,
        }
    except (StopIteration, IndexError, UnicodeError, csv.Error, ValueError, BadZipFile, InvalidFileException, KeyError) as exc:
        raise ParseFailed("流水表无法解析，需提供带列名的可检索表格") from exc
    finally:
        rows.close()
