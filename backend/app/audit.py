"""Append-only audit rows. This module never deletes them."""

from __future__ import annotations

import json
from uuid import uuid4

from sqlmodel import Session

from app.clock import now_iso
from app.limits import audit_arg_cap
from app.models import AuditLog


def _payload_text(payload: dict | None) -> str:
    encoded = json.dumps(payload or {}, ensure_ascii=False)
    cap = audit_arg_cap()
    if len(encoded) <= cap:
        return encoded
    return json.dumps({"_truncated": True, "preview": encoded[:cap]}, ensure_ascii=False)


def write_audit(
    session: Session,
    *,
    case_id: str | None,
    actor: str,
    action: str,
    payload: dict | None = None,
    commit: bool = True,
) -> AuditLog:
    row = AuditLog(
        id=str(uuid4()),
        case_id=case_id,
        actor=actor,
        action=action,
        payload_json=_payload_text(payload),
        created_at=now_iso(),
    )
    session.add(row)
    if commit:
        session.commit()
    return row
