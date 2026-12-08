"""Scoped request queue for a browser-owned shared-folder handle.

The server never opens or stores a host path. A browser keeps the selected
FileSystemDirectoryHandle locally and services short-lived list/read/write
operations through a hash-only bearer session bound to one case and Bot.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import timedelta
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import update
from sqlmodel import Session, select

from app.clock import now, now_iso, parse_iso
from app.models import Case
from app.models_shared_bridge import BotSharedBridgeSession, BotSharedFileOperation
from app.services.roster import resolve_definition

BridgeOperation = Literal["list", "read", "write"]
BRIDGE_SESSION_LEASE_SECONDS = 60
BRIDGE_OPERATION_TIMEOUT_SECONDS = 30
BRIDGE_OPERATION_LEASE_SECONDS = 10
BRIDGE_RESULT_RETENTION_SECONDS = 300
MAX_BRIDGE_PATH_BYTES = 512
MAX_BRIDGE_SEGMENT_BYTES = 255
MAX_BRIDGE_PATH_DEPTH = 32
MAX_BRIDGE_FILE_BYTES = 10 * 1024 * 1024
MAX_BRIDGE_BASE64_BYTES = 4 * ((MAX_BRIDGE_FILE_BYTES + 2) // 3)
MAX_BRIDGE_RESULT_BYTES = MAX_BRIDGE_BASE64_BYTES + 16 * 1024
MAX_BRIDGE_LIST_ENTRIES = 500
MAX_BRIDGE_PENDING_OPERATIONS = 32
MAX_BRIDGE_LEASE_ATTEMPTS = 3
MAX_BOT_OPERATION_WAIT_SECONDS = 60
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class SharedBridgeError(Exception):
    """Safe bridge error with a stable code and HTTP status."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _utf8_length(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise SharedBridgeError("invalid_unicode", "共享目录文本包含无效 Unicode 字符。", 422) from exc


def normalize_shared_path(value: Any, *, allow_root: bool = False) -> str:
    """Validate a portable path relative to the browser's selected folder."""
    if not isinstance(value, str) or "\x00" in value or "\\" in value:
        raise SharedBridgeError("invalid_path", "共享目录路径必须是相对 POSIX 路径。", 422)
    if value == "" and allow_root:
        return ""
    if not value or value.startswith("/") or _utf8_length(value) > MAX_BRIDGE_PATH_BYTES:
        raise SharedBridgeError("invalid_path", "共享目录路径为空、绝对或超出长度限制。", 422)
    parts = value.split("/")
    if len(parts) > MAX_BRIDGE_PATH_DEPTH or any(part in {"", ".", ".."} for part in parts):
        raise SharedBridgeError("invalid_path", "共享目录路径不得包含空段、`.` 或 `..`。", 422)
    if any(any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in part) for part in parts):
        raise SharedBridgeError("invalid_path", "共享目录路径不得包含控制字符。", 422)
    if _WINDOWS_DRIVE_RE.match(parts[0]):
        raise SharedBridgeError("invalid_path", "共享目录路径不得包含盘符。", 422)
    if any(_utf8_length(part) > MAX_BRIDGE_SEGMENT_BYTES for part in parts):
        raise SharedBridgeError("invalid_path", "共享目录路径段超过长度限制。", 422)
    return "/".join(parts)


def _decode_file_base64(value: Any) -> bytes:
    if not isinstance(value, str) or len(value) > MAX_BRIDGE_BASE64_BYTES:
        raise SharedBridgeError("operation_too_large", "共享目录文件最多为 10 MiB。", 413)
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SharedBridgeError("invalid_base64", "文件内容必须使用标准 Base64 编码。", 422) from exc
    if len(decoded) > MAX_BRIDGE_FILE_BYTES or base64.b64encode(decoded).decode("ascii") != value:
        raise SharedBridgeError("operation_too_large", "共享目录文件最多为 10 MiB，且 Base64 必须为规范编码。", 413)
    return decoded


def _scope_exists(session: Session, case_id: str, bot_slug: str) -> None:
    case = session.get(Case, case_id)
    definition = resolve_definition(session, case_id, bot_slug)
    if case is None or case.status == "deleting" or definition is None or definition.status != "active":
        raise SharedBridgeError("bridge_scope_not_found", "案卷或 Bot 不存在。", 404)


def _session_for_scope(session: Session, case_id: str, bot_slug: str) -> BotSharedBridgeSession | None:
    return session.exec(
        select(BotSharedBridgeSession).where(
            BotSharedBridgeSession.case_id == case_id,
            BotSharedBridgeSession.bot_slug == bot_slug,
        )
    ).first()


def _future_iso(seconds: int) -> str:
    return (now() + timedelta(seconds=seconds)).isoformat(timespec="microseconds")


def _session_is_live(row: BotSharedBridgeSession) -> bool:
    expiry = parse_iso(row.lease_expires_at)
    return row.disconnected_at is None and expiry is not None and expiry > now()


def _require_live_session(
    session: Session,
    case_id: str,
    bot_slug: str,
) -> BotSharedBridgeSession:
    row = _session_for_scope(session, case_id, bot_slug)
    if row is None or not _session_is_live(row):
        raise SharedBridgeError("bridge_not_connected", "此案卷与 Bot 当前没有有效的浏览器共享目录连接。", 409)
    return row


def bridge_is_live(session: Session, case_id: str, bot_slug: str) -> bool:
    """Return whether a case+Bot browser bridge currently has a live lease."""
    row = _session_for_scope(session, case_id, bot_slug)
    return bool(row and _session_is_live(row))


def connect_bridge(
    session: Session,
    case_id: str,
    bot_slug: str,
    *,
    write_enabled: bool = False,
) -> dict[str, Any]:
    """Rotate and return one scoped raw token; persist its digest only."""
    _scope_exists(session, case_id, bot_slug)
    if not isinstance(write_enabled, bool):
        raise SharedBridgeError("invalid_write_grant", "write_enabled 必须是布尔值。", 422)

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    timestamp = now_iso()
    expiry = _future_iso(BRIDGE_SESSION_LEASE_SECONDS)
    row = _session_for_scope(session, case_id, bot_slug)
    if row is None:
        row = BotSharedBridgeSession(
            id=uuid4().hex,
            case_id=case_id,
            bot_slug=bot_slug,
            token_hash=token_hash,
            write_enabled=write_enabled,
            connected_at=timestamp,
            heartbeat_at=timestamp,
            lease_expires_at=expiry,
        )
        session.add(row)
    else:
        _expire_operations(session, row.id)
        # Reconnect rotates the bearer token and cancels all work owned by the
        # previous browser so it cannot complete after losing its folder handle.
        operations = session.exec(
            select(BotSharedFileOperation).where(
                BotSharedFileOperation.bridge_session_id == row.id,
                BotSharedFileOperation.status.in_(["pending", "leased"]),
            )
        ).all()
        for operation in operations:
            operation.status = "cancelled"
            operation.error = "bridge_reconnected"
            operation.completed_at = timestamp
            operation.lease_expires_at = None
            operation.content_base64 = None
            session.add(operation)
        row.token_hash = token_hash
        row.write_enabled = write_enabled
        row.connected_at = timestamp
        row.heartbeat_at = timestamp
        row.lease_expires_at = expiry
        row.disconnected_at = None
        session.add(row)
    session.commit()
    session.refresh(row)
    return {
        "session_id": row.id,
        "case_id": row.case_id,
        "bot_slug": row.bot_slug,
        "token": token,
        "write_enabled": row.write_enabled,
        "lease_expires_at": row.lease_expires_at,
    }


def _token_session(
    session: Session,
    case_id: str,
    bot_slug: str,
    token: str,
    *,
    touch: bool = False,
) -> BotSharedBridgeSession:
    if not isinstance(token, str) or len(token) < 32 or len(token) > 256:
        raise SharedBridgeError("bridge_unauthorized", "共享目录会话令牌无效或已撤销。", 401)
    row = _session_for_scope(session, case_id, bot_slug)
    candidate = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if (
        row is None
        or row.token_hash is None
        or not hmac.compare_digest(row.token_hash, candidate)
        or not _session_is_live(row)
    ):
        raise SharedBridgeError("bridge_unauthorized", "共享目录会话令牌无效或已撤销。", 401)
    if touch:
        row.heartbeat_at = now_iso()
        row.lease_expires_at = _future_iso(BRIDGE_SESSION_LEASE_SECONDS)
        session.add(row)
        session.commit()
        session.refresh(row)
    return row


def heartbeat_bridge(session: Session, case_id: str, bot_slug: str, token: str) -> dict[str, Any]:
    row = _token_session(session, case_id, bot_slug, token, touch=True)
    _expire_operations(session, row.id)
    return {"connected": True, "lease_expires_at": row.lease_expires_at}


def disconnect_bridge(session: Session, case_id: str, bot_slug: str, token: str) -> dict[str, Any]:
    row = _token_session(session, case_id, bot_slug, token)
    timestamp = now_iso()
    row.token_hash = None
    row.disconnected_at = timestamp
    row.lease_expires_at = timestamp
    session.add(row)
    operations = session.exec(
        select(BotSharedFileOperation).where(
            BotSharedFileOperation.bridge_session_id == row.id,
            BotSharedFileOperation.status.in_(["pending", "leased"]),
        )
    ).all()
    for operation in operations:
        operation.status = "cancelled"
        operation.error = "bridge_disconnected"
        operation.completed_at = timestamp
        operation.lease_expires_at = None
        operation.content_base64 = None
        session.add(operation)
    session.commit()
    return {"disconnected": True}


def _expire_operations(session: Session, bridge_session_id: str) -> None:
    timestamp = now_iso()
    expired = session.exec(
        select(BotSharedFileOperation).where(
            BotSharedFileOperation.bridge_session_id == bridge_session_id,
            BotSharedFileOperation.status.in_(["pending", "leased"]),
            BotSharedFileOperation.deadline_at <= timestamp,
        )
    ).all()
    for row in expired:
        row.status = "timed_out"
        row.error = "operation_timeout"
        row.completed_at = timestamp
        row.lease_expires_at = None
        row.content_base64 = None
        session.add(row)

    cutoff = (now() - timedelta(seconds=BRIDGE_RESULT_RETENTION_SECONDS)).isoformat(timespec="microseconds")
    stale_results = session.exec(
        select(BotSharedFileOperation).where(
            BotSharedFileOperation.bridge_session_id == bridge_session_id,
            BotSharedFileOperation.status == "completed",
            BotSharedFileOperation.completed_at <= cutoff,
            BotSharedFileOperation.result_json.is_not(None),
        )
    ).all()
    for row in stale_results:
        row.result_json = None
        row.content_base64 = None
        session.add(row)

    if expired or stale_results:
        session.commit()


def sweep_expired_operation_payloads(session: Session) -> int:
    """Scrub completed file results older than the bounded retry window."""
    cutoff = (now() - timedelta(seconds=BRIDGE_RESULT_RETENTION_SECONDS)).isoformat(timespec="microseconds")
    rows = session.exec(
        select(BotSharedFileOperation).where(
            BotSharedFileOperation.status == "completed",
            BotSharedFileOperation.completed_at <= cutoff,
            BotSharedFileOperation.result_json.is_not(None),
        )
    ).all()
    for row in rows:
        row.result_json = None
        row.content_base64 = None
        session.add(row)
    if rows:
        session.commit()
    return len(rows)


def enqueue_operation(
    session: Session,
    case_id: str,
    bot_slug: str,
    operation: str,
    path: str,
    *,
    content_base64: str | None = None,
    timeout_seconds: int = BRIDGE_OPERATION_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Queue one browser file action for the exact case and Bot."""
    _scope_exists(session, case_id, bot_slug)
    if operation not in {"list", "read", "write"}:
        raise SharedBridgeError("operation_not_allowed", "共享目录只支持 list、read 和 write。", 422)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= MAX_BOT_OPERATION_WAIT_SECONDS:
        raise SharedBridgeError("invalid_operation_timeout", "共享目录操作等待时间必须在 1 到 60 秒之间。", 422)
    normalized_path = normalize_shared_path(path, allow_root=operation == "list")
    if operation == "write":
        _decode_file_base64(content_base64)
    elif content_base64 is not None:
        raise SharedBridgeError("invalid_operation_body", "list/read 操作不得包含写入 content_base64。", 422)

    bridge_session = _require_live_session(session, case_id, bot_slug)
    if operation == "write" and not bridge_session.write_enabled:
        raise SharedBridgeError("shared_write_not_granted", "共享目录写入权限尚未由用户明确授权。", 403)
    _expire_operations(session, bridge_session.id)
    pending_count = len(
        session.exec(
            select(BotSharedFileOperation.id).where(
                BotSharedFileOperation.bridge_session_id == bridge_session.id,
                BotSharedFileOperation.status.in_(["pending", "leased"]),
            )
        ).all()
    )
    if pending_count >= MAX_BRIDGE_PENDING_OPERATIONS:
        raise SharedBridgeError("operation_queue_full", "共享目录操作队列已满，请稍后重试。", 429)
    row = BotSharedFileOperation(
        id=uuid4().hex,
        bridge_session_id=bridge_session.id,
        case_id=case_id,
        bot_slug=bot_slug,
        operation=operation,
        path=normalized_path,
        content_base64=content_base64,
        status="pending",
        created_at=now_iso(),
        deadline_at=_future_iso(timeout_seconds),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _operation_payload(row)


def _operation_payload(row: BotSharedFileOperation, *, for_browser: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": row.id,
        "operation": row.operation,
        "path": row.path,
        "status": row.status,
        "created_at": row.created_at,
        "deadline_at": row.deadline_at,
        "lease_expires_at": row.lease_expires_at,
        "error": row.error,
    }
    if for_browser and row.operation == "write":
        payload["content_base64"] = row.content_base64
    if row.result_json:
        payload["result"] = json.loads(row.result_json)
    return payload


def poll_next_operation(
    session: Session,
    case_id: str,
    bot_slug: str,
    token: str,
) -> dict[str, Any] | None:
    bridge_session = _token_session(session, case_id, bot_slug, token, touch=True)
    _expire_operations(session, bridge_session.id)
    timestamp = now_iso()

    # Return expired leases to the queue, but bound retries so a disconnected
    # browser cannot keep an operation alive indefinitely.
    expired_leases = session.exec(
        select(BotSharedFileOperation).where(
            BotSharedFileOperation.bridge_session_id == bridge_session.id,
            BotSharedFileOperation.status == "leased",
            BotSharedFileOperation.lease_expires_at <= timestamp,
            BotSharedFileOperation.deadline_at > timestamp,
        )
    ).all()
    for row in expired_leases:
        row.lease_expires_at = None
        if row.attempts >= MAX_BRIDGE_LEASE_ATTEMPTS:
            row.status = "failed"
            row.error = "operation_lease_expired"
            row.completed_at = timestamp
            row.content_base64 = None
        else:
            row.status = "pending"
        session.add(row)
    if expired_leases:
        session.commit()

    candidates = session.exec(
        select(BotSharedFileOperation)
        .where(
            BotSharedFileOperation.bridge_session_id == bridge_session.id,
            BotSharedFileOperation.status == "pending",
            BotSharedFileOperation.deadline_at > timestamp,
        )
        .order_by(BotSharedFileOperation.created_at, BotSharedFileOperation.id)
        .limit(10)
    ).all()
    for row in candidates:
        lease_expiry = min(
            parse_iso(row.deadline_at),
            now() + timedelta(seconds=BRIDGE_OPERATION_LEASE_SECONDS),
        )
        lease_expiry_text = lease_expiry.isoformat(timespec="microseconds")
        claimed = session.execute(
            update(BotSharedFileOperation)
            .where(
                BotSharedFileOperation.id == row.id,
                BotSharedFileOperation.status == "pending",
                BotSharedFileOperation.deadline_at > timestamp,
            )
            .values(
                status="leased",
                lease_expires_at=lease_expiry_text,
                attempts=BotSharedFileOperation.attempts + 1,
            )
        )
        if claimed.rowcount == 1:
            session.commit()
            session.refresh(row)
            return _operation_payload(row, for_browser=True)
        session.rollback()
    return None


def _validate_operation_result(row: BotSharedFileOperation, result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise SharedBridgeError("invalid_operation_result", "浏览器操作结果必须是 JSON 对象。", 422)
    if row.operation == "read":
        content_base64 = result.get("content_base64")
        content_bytes = _decode_file_base64(content_base64)
        size_bytes = result.get("size_bytes")
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes != len(content_bytes):
            raise SharedBridgeError("invalid_operation_result", "read 结果字节数与 Base64 内容不匹配。", 422)
        return {"content_base64": content_base64, "size_bytes": size_bytes}
    if row.operation == "list":
        entries = result.get("entries")
        if not isinstance(entries, list) or len(entries) > MAX_BRIDGE_LIST_ENTRIES:
            raise SharedBridgeError("invalid_operation_result", "list 结果最多包含 500 个条目。", 413)
        truncated = result.get("truncated", False)
        if not isinstance(truncated, bool):
            raise SharedBridgeError("invalid_operation_result", "list truncated 标记必须是布尔值。", 422)
        normalized_entries = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise SharedBridgeError("invalid_operation_result", "list 条目格式无效。", 422)
            name = entry.get("name")
            kind = entry.get("kind")
            size_bytes = entry.get("size_bytes")
            if kind == "directory" and size_bytes is None:
                size_bytes = 0
            if (
                not isinstance(name, str)
                or not name
                or _utf8_length(name) > MAX_BRIDGE_SEGMENT_BYTES
                or "/" in name
                or "\\" in name
                or name in {".", ".."}
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in name)
                or not isinstance(kind, str)
                or kind not in {"file", "directory"}
                or isinstance(size_bytes, bool)
                or not isinstance(size_bytes, int)
                or size_bytes < 0
                or size_bytes > 2**40
            ):
                raise SharedBridgeError("invalid_operation_result", "list 条目越过共享目录边界或字段无效。", 422)
            normalized_entries.append(
                {"name": name, "kind": kind, "size_bytes": size_bytes}
            )
        return {"entries": normalized_entries, "truncated": truncated}
    written_bytes = result.get("written_bytes")
    expected_bytes = len(_decode_file_base64(row.content_base64 or ""))
    if isinstance(written_bytes, bool) or not isinstance(written_bytes, int) or written_bytes != expected_bytes:
        raise SharedBridgeError("invalid_operation_result", "write 结果字节数与请求内容不匹配。", 422)
    return {"written_bytes": written_bytes}


def complete_operation(
    session: Session,
    case_id: str,
    bot_slug: str,
    token: str,
    operation_id: str,
    *,
    ok: bool,
    result: Any = None,
    error: str | None = None,
) -> dict[str, Any]:
    bridge_session = _token_session(session, case_id, bot_slug, token, touch=True)
    row = session.get(BotSharedFileOperation, operation_id)
    if row is None or row.bridge_session_id != bridge_session.id or row.case_id != case_id or row.bot_slug != bot_slug:
        raise SharedBridgeError("operation_not_found", "共享目录操作不存在。", 404)
    if row.status != "leased":
        raise SharedBridgeError("operation_not_leased", "共享目录操作当前没有有效租约。", 409)
    lease_expiry = parse_iso(row.lease_expires_at)
    deadline = parse_iso(row.deadline_at)
    if lease_expiry is None or lease_expiry <= now() or deadline is None or deadline <= now():
        row.status = "timed_out"
        row.error = "operation_timeout"
        row.completed_at = now_iso()
        row.lease_expires_at = None
        row.content_base64 = None
        session.add(row)
        session.commit()
        raise SharedBridgeError("operation_timeout", "共享目录操作租约已过期。", 409)
    if not isinstance(ok, bool) or (ok and (result is None or error is not None)) or (
        not ok and (error is None or result is not None)
    ):
        raise SharedBridgeError("invalid_operation_completion", "完成结果必须符合 {ok,result} 或 {ok:false,error} 格式。", 422)
    if not ok:
        if not isinstance(error, str) or not error or _utf8_length(error) > 512:
            raise SharedBridgeError("invalid_operation_completion", "error 必须是最多 512 字节的非空文本。", 422)
        row.status = "failed"
        row.error = error
        row.result_json = None
        row.content_base64 = None
    else:
        safe_result = _validate_operation_result(row, result)
        try:
            result_json = json.dumps(safe_result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise SharedBridgeError("invalid_operation_result", "操作结果不是有效 JSON。", 422) from exc
        if len(result_json.encode("utf-8")) > MAX_BRIDGE_RESULT_BYTES:
            raise SharedBridgeError("operation_result_too_large", "操作结果超出 10 MiB 文件传输限制。", 413)
        row.status = "completed"
        row.error = None
        row.result_json = result_json
        row.content_base64 = None
    row.completed_at = now_iso()
    row.lease_expires_at = None
    session.add(row)
    session.commit()
    session.refresh(row)
    return _operation_payload(row)


def get_operation(session: Session, case_id: str, bot_slug: str, operation_id: str) -> dict[str, Any]:
    _scope_exists(session, case_id, bot_slug)
    bridge_session = _require_live_session(session, case_id, bot_slug)
    row = session.get(BotSharedFileOperation, operation_id)
    if row is None or row.bridge_session_id != bridge_session.id or row.case_id != case_id or row.bot_slug != bot_slug:
        raise SharedBridgeError("operation_not_found", "共享目录操作不存在。", 404)
    _expire_operations(session, bridge_session.id)
    session.refresh(row)
    return _operation_payload(row)


def request_operation_for_bot(
    session: Session,
    case_id: str,
    bot_slug: str,
    operation: str,
    path: str,
    *,
    content_base64: str | None = None,
    timeout_seconds: int = BRIDGE_OPERATION_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Queue an operation for the browser and wait for its bounded result."""
    queued = enqueue_operation(
        session,
        case_id,
        bot_slug,
        operation,
        path,
        content_base64=content_base64,
        timeout_seconds=timeout_seconds,
    )
    operation_id = queued["id"]
    stop_at = time.monotonic() + timeout_seconds
    while time.monotonic() < stop_at:
        session.expire_all()
        current = get_operation(session, case_id, bot_slug, operation_id)
        status = current["status"]
        if status == "completed":
            # Keep the payload only in this bounded in-memory handoff. In
            # particular, read results can contain 10 MiB of Base64; retaining
            # that value in the operation table would duplicate user files in
            # SQLite after the Bot has received the result.
            result = current["result"]
            row = session.get(BotSharedFileOperation, operation_id)
            bridge_session = _session_for_scope(session, case_id, bot_slug)
            if row is not None and bridge_session is not None and row.bridge_session_id == bridge_session.id:
                row.result_json = None
                row.content_base64 = None
                session.add(row)
                session.commit()
            return result
        if status == "timed_out":
            raise SharedBridgeError("operation_timeout", "浏览器共享目录操作超时。", 504)
        if status == "failed":
            raise SharedBridgeError(
                "browser_operation_failed",
                (current.get("error") or "浏览器共享目录操作失败。")[:300],
                502,
            )
        if status == "cancelled":
            raise SharedBridgeError("bridge_operation_cancelled", "浏览器共享目录连接已结束。", 409)
        time.sleep(min(0.05, max(0.0, stop_at - time.monotonic())))
    # Mark the record timed out even when the wall-clock wait reaches the edge
    # between two poll iterations.
    session.expire_all()
    final = get_operation(session, case_id, bot_slug, operation_id)
    if final["status"] == "completed":
        result = final["result"]
        row = session.get(BotSharedFileOperation, operation_id)
        bridge_session = _session_for_scope(session, case_id, bot_slug)
        if row is not None and bridge_session is not None and row.bridge_session_id == bridge_session.id:
            row.result_json = None
            row.content_base64 = None
            session.add(row)
            session.commit()
        return result
    raise SharedBridgeError("operation_timeout", "浏览器共享目录操作超时。", 504)
