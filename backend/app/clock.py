"""Asia/Shanghai timestamps stored as ISO-8601 strings."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


def now() -> datetime:
    return datetime.now(SHANGHAI)


def now_iso() -> str:
    return now().isoformat(timespec="microseconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI)


def reminder_after_seconds() -> int:
    raw = os.environ.get("WAITING_REMINDER_SECONDS", "86400")
    try:
        return max(0, int(raw))
    except ValueError:
        return 86400
