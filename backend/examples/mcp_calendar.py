"""Export iCalendar and RFC 5322 drafts without sending email."""

import re
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.policy import SMTP
from uuid import uuid4

from examples.mcp_http import serve


def _ics_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _fold(line: str) -> str:
    parts = []
    buffer = ""
    for character in line:
        if len((buffer + character).encode("utf-8")) > 75:
            parts.append(buffer)
            buffer = " "
        buffer += character
    return "\r\n".join([*parts, buffer])


def export_calendar(arguments: dict) -> dict:
    rows = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//A-leggo Efango//Legal deadlines//ZH", "CALSCALE:GREGORIAN"]
    for item in arguments["deadlines"]:
        day = date.fromisoformat(item["date"])
        rows.extend([
            "BEGIN:VEVENT", f"UID:{uuid4().hex}@aleggo.local",
            "DTSTAMP:" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            "DTSTART;VALUE=DATE:" + day.strftime("%Y%m%d"),
            "DTEND;VALUE=DATE:" + (day + timedelta(days=1)).strftime("%Y%m%d"),
            "SUMMARY:" + _ics_text(item["label"]),
            "DESCRIPTION:请依据送达文书和实际程序核验日期。", "END:VEVENT",
        ])
    rows.append("END:VCALENDAR")
    return {"filename": "legal-deadlines.ics", "media_type": "text/calendar",
            "content": "\r\n".join(map(_fold, rows)) + "\r\n"}


def draft_email(arguments: dict) -> dict:
    recipient = arguments["recipient"].strip()
    if not re.fullmatch(r"[\w.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", recipient):
        raise ValueError("Malformed email address")
    day = date.fromisoformat(arguments["date"])
    message = EmailMessage(policy=SMTP)
    message["To"] = recipient
    message["Subject"] = "案卷期间提醒草稿"
    message.set_content(f"{arguments['label']}\n登记日期：{day.isoformat()}\n请核对送达、起算与顺延。\n")
    return {"filename": "legal-deadline.eml", "media_type": "message/rfc822", "content": message.as_string()}


_DATE = {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"}
_LABEL = {"type": "string", "minLength": 1, "maxLength": 200}
_DEADLINE = {
    "type": "object", "properties": {"date": _DATE, "label": _LABEL},
    "required": ["date", "label"], "additionalProperties": False,
}
TOOLS = [
    {"name": "export_deadline_calendar", "description": "Build a local all-day .ics calendar from explicitly supplied deadlines.",
     "annotations": {"readOnlyHint": False, "destructiveHint": False},
     "inputSchema": {"type": "object", "properties": {
         "deadlines": {"type": "array", "minItems": 1, "maxItems": 60, "items": _DEADLINE},
     }, "required": ["deadlines"], "additionalProperties": False}},
    {"name": "draft_deadline_email", "description": "Create a local email draft with a supplied deadline. Does not send email.",
     "annotations": {"readOnlyHint": False, "destructiveHint": False},
     "inputSchema": {"type": "object", "properties": {
         "date": _DATE, "label": _LABEL, "recipient": {"type": "string", "maxLength": 254},
     }, "required": ["date", "label", "recipient"], "additionalProperties": False}},
]
app = serve("A-leggo Calendar", TOOLS, {"export_deadline_calendar": export_calendar, "draft_deadline_email": draft_email})
