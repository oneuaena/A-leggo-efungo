"""Secure pairing and request authorization for mobile companion devices.

This module implements credential and database primitives only. The API
middleware must still decide which remote routes are permitted, map each route
to an operation scope, and pass the route's case ID to ``verify_device_token``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import update
from sqlmodel import Session

from app.audit import write_audit
from app.clock import now, now_iso, parse_iso
from app.models import Case
from app.models_pairing import DevicePairingChallenge, PairedDevice

PAIRING_SECRET_ENV = "DEVICE_PAIRING_SECRET"
PAIRING_CODE_TTL_SECONDS = 5 * 60
ACCESS_TOKEN_TTL_SECONDS = 15 * 60
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60
DEVICE_ONLINE_WINDOW_SECONDS = 90
TOKEN_ISSUER = "aleggo-efango"
TOKEN_AUDIENCE = "aleggo-efango-device"

# Scopes are deliberately finite: a challenge cannot grant a wildcard or an
# operation the server does not know how to gate. The route middleware selects
# the precise scope required by each API operation.
ALLOWED_DEVICE_SCOPES = frozenset(
    {
        "case:read",
        "case:write",
        "bot:read",
        "bot:write",
        "messages:read",
        "messages:write",
        "approvals:read",
        "approvals:write",
        "routines:read",
        "routines:write",
        "files:read",
        "files:write",
        "audit:read",
        "computer:read",
        "computer:control",
        "device:heartbeat",
    }
)
DEFAULT_DEVICE_SCOPES = tuple(sorted(ALLOWED_DEVICE_SCOPES - {"computer:control"}))
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class PairingError(Exception):
    """Base class for expected pairing failures."""


class PairingConfigurationError(PairingError):
    """The persistent signing secret is absent or too weak."""


class InvalidPairingCode(PairingError):
    """Pairing code is malformed, unknown, expired, consumed, or replayed."""


class InvalidPairingRequest(PairingError):
    """A local owner supplied invalid case or operation grants."""


class UnknownCase(PairingError):
    """A requested case is absent or being deleted."""


class UnknownDevice(PairingError):
    """The local owner attempted to revoke an unknown device."""


@dataclass(frozen=True)
class PairingChallengeResult:
    challenge_id: str
    pairing_code: str
    case_ids: tuple[str, ...]
    scopes: tuple[str, ...]
    created_at: str
    expires_at: str
    expires_in_seconds: int


@dataclass(frozen=True)
class PairedDeviceResult:
    device_id: str
    label: str
    case_ids: tuple[str, ...]
    scopes: tuple[str, ...]
    access_token: str
    refresh_token: str
    token_type: str
    token_expires_at: int
    refresh_token_expires_at: int
    created_at: str


def _signing_secret() -> bytes:
    raw = os.environ.get(PAIRING_SECRET_ENV, "")
    secret = raw.strip().encode("utf-8")
    if len(secret) < 32:
        raise PairingConfigurationError(
            f"{PAIRING_SECRET_ENV} must be configured as a persistent secret of at least 32 bytes"
        )
    return secret


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    if not value or not _B64URL_RE.fullmatch(value):
        raise ValueError("invalid base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _make_access_token(*, device_id: str, case_ids: list[str], scopes: list[str]) -> tuple[str, int]:
    secret = _signing_secret()
    issued_at = int(time.time())
    expires_at = issued_at + ACCESS_TOKEN_TTL_SECONDS
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "aud": TOKEN_AUDIENCE,
        "cases": sorted(case_ids),
        "exp": expires_at,
        "iat": issued_at,
        "iss": TOKEN_ISSUER,
        "jti": secrets.token_urlsafe(18),
        "scope": sorted(scopes),
        "sub": device_id,
        "ver": 1,
    }
    signing_input = f"{_b64url_encode(_canonical_json(header))}.{_b64url_encode(_canonical_json(claims))}"
    signature = hmac.new(secret, signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}", expires_at


def _normalize_cases(session: Session, case_ids: list[str] | tuple[str, ...]) -> list[str]:
    if len(case_ids) > 100 or any(not isinstance(item, str) or not item.strip() for item in case_ids):
        raise InvalidPairingRequest("case_ids must contain at most 100 non-empty IDs")
    normalized = [item.strip() for item in case_ids]
    if len(set(normalized)) != len(normalized):
        raise InvalidPairingRequest("case_ids must not contain duplicates")
    if any(len(case_id) > 128 for case_id in normalized):
        raise InvalidPairingRequest("case ID is too long")
    for case_id in normalized:
        case = session.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise UnknownCase("案卷不存在或正在删除")
    return sorted(normalized)


def _normalize_scopes(scopes: list[str] | tuple[str, ...] | None) -> list[str]:
    requested = list(DEFAULT_DEVICE_SCOPES if scopes is None else scopes)
    if not requested or len(requested) > len(ALLOWED_DEVICE_SCOPES):
        raise InvalidPairingRequest("至少需要一个有效操作权限")
    if any(not isinstance(scope, str) for scope in requested):
        raise InvalidPairingRequest("操作权限无效")
    normalized = [scope.strip() for scope in requested]
    if len(set(normalized)) != len(normalized):
        raise InvalidPairingRequest("操作权限不能重复")
    if any(scope not in ALLOWED_DEVICE_SCOPES for scope in normalized):
        raise InvalidPairingRequest("包含不支持的操作权限")
    normalized.append("device:heartbeat")
    return sorted(set(normalized))


def _new_refresh_token(device_id: str) -> tuple[str, int]:
    """Create an opaque, device-addressed refresh credential for atomic rotation."""
    expires_at = int(time.time()) + REFRESH_TOKEN_TTL_SECONDS
    return f"ef1.{device_id}.{secrets.token_urlsafe(48)}", expires_at


def _audit_cases(
    session: Session,
    *,
    case_ids: list[str],
    actor: str,
    action: str,
    payload: dict[str, Any],
) -> None:
    if not case_ids:
        write_audit(session, case_id=None, actor=actor, action=action, payload=payload, commit=False)
        return
    for case_id in case_ids:
        write_audit(session, case_id=case_id, actor=actor, action=action, payload=payload, commit=False)


def create_pairing_challenge(
    session: Session,
    *,
    case_ids: list[str] | tuple[str, ...] = (),
    scopes: list[str] | tuple[str, ...] | None = None,
) -> PairingChallengeResult:
    """Create a short-lived one-time code after a local owner selects grants."""
    _signing_secret()  # Do not issue apparently usable codes without token signing configured.
    bound_cases = _normalize_cases(session, case_ids)
    granted_scopes = _normalize_scopes(scopes)
    if any(scope != "device:heartbeat" for scope in granted_scopes) and not bound_cases:
        raise InvalidPairingRequest("案卷操作权限必须绑定至少一个案卷")
    code = secrets.token_urlsafe(32)
    challenge_id = secrets.token_urlsafe(18)
    created = now()
    expires = created + timedelta(seconds=PAIRING_CODE_TTL_SECONDS)
    created_text = created.isoformat(timespec="microseconds")
    expires_text = expires.isoformat(timespec="microseconds")
    row = DevicePairingChallenge(
        id=challenge_id,
        code_hash=_sha256_hex(code),
        case_ids=bound_cases,
        scopes=granted_scopes,
        created_at=created_text,
        expires_at=expires_text,
    )
    session.add(row)
    _audit_cases(
        session,
        case_ids=bound_cases,
        actor="local_owner",
        action="device_pairing_challenge_created",
        payload={"challenge_id": challenge_id, "scopes": granted_scopes},
    )
    session.commit()
    return PairingChallengeResult(
        challenge_id=challenge_id,
        pairing_code=code,
        case_ids=tuple(bound_cases),
        scopes=tuple(granted_scopes),
        created_at=created_text,
        expires_at=expires_text,
        expires_in_seconds=PAIRING_CODE_TTL_SECONDS,
    )


def exchange_pairing_code(
    session: Session,
    *,
    challenge_id: str,
    pairing_code: str,
    label: str,
) -> PairedDeviceResult:
    """Atomically consume a challenge and bind one device to its fixed grants."""
    _signing_secret()
    if not isinstance(pairing_code, str) or not pairing_code or len(pairing_code) > 200:
        raise InvalidPairingCode("配对码无效或已过期")
    normalized_label = " ".join(label.split()) if isinstance(label, str) else ""
    if not normalized_label or len(normalized_label) > 80 or any(ord(ch) < 32 for ch in normalized_label):
        raise InvalidPairingRequest("设备名称必须为 1 到 80 个可见字符")

    challenge = session.get(DevicePairingChallenge, challenge_id)
    supplied_hash = _sha256_hex(pairing_code)
    if challenge is None or not hmac.compare_digest(challenge.code_hash, supplied_hash):
        raise InvalidPairingCode("配对码无效或已过期")
    if challenge.consumed_at is not None:
        raise InvalidPairingCode("配对码无效或已过期")
    expires_at = parse_iso(challenge.expires_at)
    if expires_at is None or expires_at <= now():
        raise InvalidPairingCode("配对码无效或已过期")

    bound_cases = _normalize_cases(session, list(challenge.case_ids or []))
    granted_scopes = _normalize_scopes(list(challenge.scopes or []))
    if any(scope != "device:heartbeat" for scope in granted_scopes) and not bound_cases:
        raise InvalidPairingRequest("案卷操作权限必须绑定至少一个案卷")
    device_id = secrets.token_urlsafe(18)
    token, token_expires_at = _make_access_token(
        device_id=device_id,
        case_ids=bound_cases,
        scopes=granted_scopes,
    )
    refresh_token, refresh_expires_at = _new_refresh_token(device_id)
    timestamp = now_iso()
    device = PairedDevice(
        id=device_id,
        label=normalized_label,
        case_ids=bound_cases,
        scopes=granted_scopes,
        token_hash=_sha256_hex(token),
        token_expires_at=token_expires_at,
        refresh_token_hash=_sha256_hex(refresh_token),
        refresh_expires_at=refresh_expires_at,
        created_at=timestamp,
        last_seen_at=timestamp,
    )

    # Conditional UPDATE makes consumption one-use even when two exchanges race.
    consumed = session.execute(
        update(DevicePairingChallenge)
        .where(
            DevicePairingChallenge.id == challenge_id,
            DevicePairingChallenge.consumed_at.is_(None),
            DevicePairingChallenge.expires_at > now_iso(),
            DevicePairingChallenge.code_hash == challenge.code_hash,
        )
        .values(consumed_at=timestamp)
    )
    if consumed.rowcount != 1:
        session.rollback()
        raise InvalidPairingCode("配对码无效或已过期")

    session.add(device)
    _audit_cases(
        session,
        case_ids=bound_cases,
        actor=f"device:{device_id}",
        action="device_paired",
        payload={"device_id": device_id, "label": normalized_label, "scopes": granted_scopes},
    )
    session.commit()
    return PairedDeviceResult(
        device_id=device_id,
        label=normalized_label,
        case_ids=tuple(bound_cases),
        scopes=tuple(granted_scopes),
        access_token=token,
        refresh_token=refresh_token,
        token_type="Bearer",
        token_expires_at=token_expires_at,
        refresh_token_expires_at=refresh_expires_at,
        created_at=timestamp,
    )


def refresh_device_session(session: Session, refresh_token: str) -> PairedDeviceResult | None:
    """Rotate the refresh credential and mint a new short-lived access token.

    Refresh tokens are opaque, high-entropy values stored only as hashes. The
    conditional update makes each refresh token single-use; reuse of a rotated
    token cannot revive the session.
    """
    try:
        _signing_secret()
    except PairingConfigurationError:
        return None
    if not isinstance(refresh_token, str) or len(refresh_token) > 512:
        return None
    pieces = refresh_token.split(".", 2)
    if len(pieces) != 3 or pieces[0] != "ef1" or not pieces[1] or not pieces[2]:
        return None
    device = session.get(PairedDevice, pieces[1])
    if device is None or not device.refresh_token_hash or not hmac.compare_digest(
        device.refresh_token_hash, _sha256_hex(refresh_token)
    ):
        return None
    current_epoch = int(time.time())
    if (
        device.revoked_at is not None
        or device.refresh_expires_at is None
        or device.refresh_expires_at <= current_epoch
    ):
        return None

    case_ids = sorted(device.case_ids or [])
    scopes = sorted(device.scopes or [])
    access_token, access_expires_at = _make_access_token(
        device_id=device.id,
        case_ids=case_ids,
        scopes=scopes,
    )
    rotated_refresh_token, refresh_expires_at = _new_refresh_token(device.id)
    timestamp = now_iso()
    old_refresh_hash = device.refresh_token_hash
    updated = session.execute(
        update(PairedDevice)
        .where(
            PairedDevice.id == device.id,
            PairedDevice.revoked_at.is_(None),
            PairedDevice.refresh_token_hash == old_refresh_hash,
            PairedDevice.refresh_expires_at > current_epoch,
        )
        .values(
            token_hash=_sha256_hex(access_token),
            token_expires_at=access_expires_at,
            refresh_token_hash=_sha256_hex(rotated_refresh_token),
            refresh_expires_at=refresh_expires_at,
            last_seen_at=timestamp,
        )
    )
    if updated.rowcount != 1:
        session.rollback()
        return None
    _audit_cases(
        session,
        case_ids=case_ids,
        actor=f"device:{device.id}",
        action="device_session_refreshed",
        payload={"device_id": device.id},
    )
    session.commit()
    return PairedDeviceResult(
        device_id=device.id,
        label=device.label,
        case_ids=tuple(case_ids),
        scopes=tuple(scopes),
        access_token=access_token,
        refresh_token=rotated_refresh_token,
        token_type="Bearer",
        token_expires_at=access_expires_at,
        refresh_token_expires_at=refresh_expires_at,
        created_at=device.created_at,
    )


def verify_device_token(
    session: Session,
    token: str,
    *,
    case_id: str | None = None,
    required_scope: str | None = None,
) -> dict[str, Any] | None:
    """Validate an access token for middleware or a protected route.

    Returns normalized claims (including ``device_id``, ``case_ids`` and
    ``scopes``) on success and ``None`` for every authentication failure. The
    check is read-only. Callers must require a specific ``required_scope`` and
    pass the request's exact case ID for case-scoped routes.
    """
    # A cryptographically valid token alone is never sufficient authorization.
    # Callers must name the route's operation and exact case binding.
    if required_scope is None:
        return None
    if required_scope != "device:heartbeat" and case_id is None:
        return None
    try:
        secret = _signing_secret()
        if not isinstance(token, str) or not token or len(token) > 8192:
            return None
        pieces = token.split(".")
        if len(pieces) != 3:
            return None
        signing_input = f"{pieces[0]}.{pieces[1]}"
        provided_signature = _b64url_decode(pieces[2])
        expected_signature = hmac.new(secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(provided_signature, expected_signature):
            return None
        header = json.loads(_b64url_decode(pieces[0]))
        payload = json.loads(_b64url_decode(pieces[1]))
        if not isinstance(header, dict) or header != {"alg": "HS256", "typ": "JWT"}:
            return None
        if not isinstance(payload, dict):
            return None
        if (
            payload.get("iss") != TOKEN_ISSUER
            or payload.get("aud") != TOKEN_AUDIENCE
            or payload.get("ver") != 1
            or not isinstance(payload.get("sub"), str)
            or not isinstance(payload.get("jti"), str)
            or not isinstance(payload.get("iat"), int)
            or not isinstance(payload.get("exp"), int)
            or not isinstance(payload.get("cases"), list)
            or not all(isinstance(item, str) for item in payload["cases"])
            or not isinstance(payload.get("scope"), list)
            or not all(isinstance(item, str) for item in payload["scope"])
        ):
            return None
        issued_at = payload["iat"]
        expires_at = payload["exp"]
        current = int(time.time())
        if issued_at > current + 30 or expires_at <= current or expires_at <= issued_at:
            return None
        if expires_at - issued_at > ACCESS_TOKEN_TTL_SECONDS:
            return None
        case_ids = payload["cases"]
        scopes = payload["scope"]
        if len(set(case_ids)) != len(case_ids) or len(set(scopes)) != len(scopes):
            return None
        if any(scope not in ALLOWED_DEVICE_SCOPES for scope in scopes):
            return None
        if "device:heartbeat" not in scopes:
            return None
        if required_scope not in ALLOWED_DEVICE_SCOPES or required_scope not in scopes:
            return None
        if case_id is not None and case_id not in case_ids:
            return None

        device = session.get(PairedDevice, payload["sub"])
        if (
            device is None
            or device.revoked_at is not None
            or not device.token_hash
            or device.token_expires_at != expires_at
            or sorted(device.case_ids or []) != sorted(case_ids)
            or sorted(device.scopes or []) != sorted(scopes)
        ):
            return None
        if not hmac.compare_digest(device.token_hash, _sha256_hex(token)):
            return None
        if case_id is not None:
            case = session.get(Case, case_id)
            if case is None or case.status == "deleting":
                return None
        return {
            "device_id": device.id,
            "sub": device.id,
            "jti": payload["jti"],
            "issued_at": issued_at,
            "expires_at": expires_at,
            "case_ids": tuple(sorted(case_ids)),
            "scopes": tuple(sorted(scopes)),
        }
    except (PairingConfigurationError, ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def record_device_heartbeat(session: Session, token: str) -> dict[str, Any] | None:
    """Touch online state only after authenticating the heartbeat capability."""
    claims = verify_device_token(session, token, required_scope="device:heartbeat")
    if claims is None:
        return None
    timestamp = now_iso()
    token_hash = _sha256_hex(token)
    touched = session.execute(
        update(PairedDevice)
        .where(
            PairedDevice.id == claims["device_id"],
            PairedDevice.revoked_at.is_(None),
            PairedDevice.token_hash == token_hash,
            PairedDevice.token_expires_at > int(time.time()),
        )
        .values(last_seen_at=timestamp)
    )
    if touched.rowcount != 1:
        session.rollback()
        return None
    session.commit()
    return {"device_id": claims["device_id"], "last_seen_at": timestamp, "online": True}


def list_paired_devices(session: Session) -> list[dict[str, Any]]:
    """Return owner-facing device status without credentials."""
    rows = session.query(PairedDevice).order_by(PairedDevice.created_at.desc()).all()
    current_epoch = int(time.time())
    current_time = now()
    result = []
    for row in rows:
        active = (
            row.revoked_at is None
            and row.refresh_expires_at is not None
            and row.refresh_expires_at > current_epoch
        )
        last_seen = parse_iso(row.last_seen_at)
        online = bool(
            active
            and last_seen is not None
            and (current_time - last_seen).total_seconds() <= DEVICE_ONLINE_WINDOW_SECONDS
        )
        if row.revoked_at is not None:
            status = "revoked"
        elif not active:
            status = "expired"
        else:
            status = "online" if online else "offline"
        result.append(
            {
                "id": row.id,
                "label": row.label,
                "case_ids": list(row.case_ids or []),
                "scopes": list(row.scopes or []),
                "created_at": row.created_at,
                "last_seen_at": row.last_seen_at,
                "token_expires_at": row.token_expires_at,
                "refresh_expires_at": row.refresh_expires_at,
                "status": status,
                "online": online,
                "revoked_at": row.revoked_at,
            }
        )
    return result


def revoke_paired_device(session: Session, device_id: str) -> dict[str, Any]:
    """Revoke the device and immediately invalidate its currently active token."""
    device = session.get(PairedDevice, device_id)
    if device is None:
        raise UnknownDevice("配对设备不存在")
    if device.revoked_at is None:
        timestamp = now_iso()
        device.revoked_at = timestamp
        device.token_hash = None
        device.refresh_token_hash = None
        _audit_cases(
            session,
            case_ids=list(device.case_ids or []),
            actor="local_owner",
            action="device_pairing_revoked",
            payload={"device_id": device.id},
        )
        session.add(device)
        session.commit()
    return {"id": device.id, "revoked_at": device.revoked_at, "status": "revoked"}


def get_pairing_challenge_status(session: Session, challenge_id: str) -> dict[str, Any] | None:
    """Return owner-safe challenge state without exposing its one-time code."""
    row = session.get(DevicePairingChallenge, challenge_id)
    if row is None:
        return None
    if row.consumed_at is not None:
        status = "claimed"
    elif (expiry := parse_iso(row.expires_at)) is None or expiry <= now():
        status = "expired"
    else:
        status = "pending"
    return {
        "challenge_id": row.id,
        "status": status,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "consumed_at": row.consumed_at,
        "case_ids": list(row.case_ids or []),
        "scopes": list(row.scopes or []),
    }


def required_device_scope(method: str, path: str) -> str | None:
    """Map supported case routes to their required scope; unknown paths deny.

    The network middleware must still restrict remote routes to these case
    routes, require ``case_id`` from the same path, and call
    ``verify_device_token`` on every request. Pair-management endpoints are
    intentionally excluded because owner-only routes stay loopback-bound.
    """
    method = method.upper()
    parts = [part for part in path.split("?")[0].split("/") if part]
    if len(parts) < 3 or parts[:2] != ["api", "cases"]:
        return None
    tail = parts[3:]
    if not tail:
        return "case:read" if method == "GET" else "case:write" if method in {"PATCH", "POST", "DELETE"} else None

    first = tail[0]
    if first == "stream":
        return "case:read" if method == "GET" and len(tail) == 1 else None
    if first == "messages":
        if method == "GET" and len(tail) == 1:
            return "messages:read"
        if method == "POST" and (len(tail) == 1 or (len(tail) == 2 and tail[1] in {"stream", "read"})):
            return "messages:write"
        return None
    if first == "evidence":
        if method == "GET" and len(tail) in {2, 3} and (len(tail) == 2 or tail[2] == "original"):
            return "files:read"
        if method == "POST" and (len(tail) == 1 or len(tail) == 2 and tail[1] in {"batch", "text"}):
            return "files:write"
        if method == "DELETE" and len(tail) == 2:
            return "files:write"
        return None
    if first == "deliverables":
        return "files:read" if method == "GET" and len(tail) in {1, 2} and (len(tail) == 1 or tail[1] == "export") else None
    if first == "actions":
        if method == "GET" and len(tail) == 1:
            return "approvals:read"
        if method == "POST" and len(tail) == 3 and tail[2] == "submit":
            return "approvals:write"
        return None
    if first == "audit":
        return "audit:read" if method == "GET" and len(tail) == 1 else None
    if first == "connectors":
        if method == "GET" and len(tail) == 1:
            return "approvals:read"
        if method == "POST" and len(tail) == 3 and tail[1] == "approvals":
            return "approvals:write"
        if (
            method == "POST"
            and len(tail) == 5
            and tail[2] == "tools"
            and tail[4] in {"approve", "reject"}
        ):
            return "approvals:write"
        return None
    if first == "artifacts":
        if method == "GET" and len(tail) in {3, 4} and tail[2] == "versions":
            return "files:read"
        if method == "POST" and len(tail) == 3 and tail[2] == "versions":
            return "files:write"
        return None
    if first in {"lawyer-review"}:
        return "approvals:read" if method == "GET" else "approvals:write" if method == "POST" else None
    if first == "agent-memories":
        if method == "GET" and len(tail) == 1:
            return "bot:read"
        if method == "POST" and len(tail) == 3 and tail[2] in {"review", "archive"}:
            return "approvals:write"
        return None
    if first == "bots":
        if len(tail) == 5 and tail[2:4] == ["computer", "desktop"]:
            if tail[4] == "control":
                return "computer:read" if method == "GET" else "computer:control" if method == "PUT" else None
            if method == "GET" and tail[4] == "screenshot":
                return "computer:read"
            if method == "POST" and tail[4] == "call":
                return "computer:control"
            return None
        if method == "GET" and len(tail) == 1:
            return "bot:read"
        if method == "POST" and len(tail) == 1:
            return "bot:write"
        if method == "POST" and len(tail) == 3 and tail[2] == "retire":
            return "bot:write"
        return None
    if first == "bot-templates":
        return "bot:write" if method == "POST" and len(tail) == 2 else None
    if first == "bot-groups":
        if method == "GET" and len(tail) == 1:
            return "bot:read"
        if method == "POST" and len(tail) == 1:
            return "bot:write"
        if len(tail) == 3 and tail[2] == "messages":
            return "messages:read" if method == "GET" else "messages:write" if method == "POST" else None
        if method == "POST" and len(tail) == 3 and tail[2] in {"archive", "restore"}:
            return "bot:write"
        return None
    if first == "bot-routines":
        if method == "GET" and len(tail) == 1:
            return "routines:read"
        if method == "POST" and (len(tail) == 1 or tail[-1] in {"custom", "run-now"}):
            return "routines:write"
        if method == "PATCH" and len(tail) == 2:
            return "routines:write"
        if method == "DELETE" and len(tail) == 2:
            return "routines:write"
        return None
    if first == "bot-routine-runs":
        return "routines:read" if method == "GET" and len(tail) == 1 else None
    if first == "analytics":
        return "case:read" if method == "GET" and len(tail) == 1 else None
    if first == "search":
        return "case:read" if method == "GET" and len(tail) == 1 else None
    if first == "war-room":
        return "case:read" if method == "GET" and len(tail) == 1 else None
    if first == "mock-hearing":
        if method == "GET" and len(tail) == 1:
            return "case:read"
        if method == "POST" and (len(tail) == 2 and tail[1] == "generate" or len(tail) == 3 and tail[2] == "answer"):
            return "case:write"
        return None
    if first in {"region", "start", "resume", "stop", "archive"}:
        if (first == "region" and method == "PATCH" and len(tail) == 1) or (
            first != "region" and method == "POST" and len(tail) == 1
        ):
            return "case:write"
        return None
    if first == "demo" and method == "POST" and len(tail) == 2 and tail[1] == "supplement":
        return "case:write"
    return None
