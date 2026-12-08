"""Owner-managed device pairing endpoints and device session maintenance."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.db import session as open_session
from app.services.device_pairing import (
    PAIRING_CODE_TTL_SECONDS,
    InvalidPairingCode,
    InvalidPairingRequest,
    PairingConfigurationError,
    UnknownCase,
    UnknownDevice,
    create_pairing_challenge,
    exchange_pairing_code,
    get_pairing_challenge_status,
    list_paired_devices,
    record_device_heartbeat,
    refresh_device_session,
    revoke_paired_device,
)

router = APIRouter(prefix="/api/pairing", tags=["device-pairing"])


class PairingChallengeRequest(BaseModel):
    case_ids: list[str] = Field(default_factory=list, max_length=100)
    scopes: list[str] | None = None


class PairingExchangeRequest(BaseModel):
    challenge_id: str = Field(min_length=1, max_length=100)
    pairing_code: str = Field(min_length=1, max_length=200)
    label: str = Field(min_length=1, max_length=80)


class PairingRefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=512)


def _require_loopback_owner(request: Request) -> None:
    """Keep owner-only pairing administration loopback-bound even after LAN auth."""
    peer = request.client.host if request.client is not None else ""
    try:
        address = ipaddress.ip_address(peer.split("%", 1)[0])
        loopback = address.is_loopback or bool(
            address.version == 6 and address.ipv4_mapped and address.ipv4_mapped.is_loopback
        )
    except ValueError:
        loopback = peer.lower().rstrip(".") == "localhost"
    def local_authority(authority: str | None) -> bool:
        if not authority:
            return False
        try:
            hostname = urlsplit(f"//{authority}").hostname
        except ValueError:
            return False
        if not hostname:
            return False
        if hostname.lower().rstrip(".") == "localhost":
            return True
        try:
            host_address = ipaddress.ip_address(hostname.split("%", 1)[0])
            return host_address.is_loopback or bool(
                host_address.version == 6 and host_address.ipv4_mapped and host_address.ipv4_mapped.is_loopback
            )
        except ValueError:
            return False

    forwarded_hosts = [
        value.strip()
        for value in request.headers.get("x-forwarded-host", "").split(",")
        if value.strip()
    ]
    request_authority_is_local = local_authority(request.headers.get("host"))
    forwarded_authorities_are_local = all(local_authority(value) for value in forwarded_hosts)
    if not loopback or not request_authority_is_local or not forwarded_authorities_are_local:
        raise HTTPException(status_code=403, detail="设备配对管理仅允许本机所有者操作")


def _is_loopback_peer(request: Request) -> bool:
    peer = request.client.host if request.client is not None else ""
    try:
        address = ipaddress.ip_address(peer.split("%", 1)[0])
        return address.is_loopback or bool(
            address.version == 6 and address.ipv4_mapped and address.ipv4_mapped.is_loopback
        )
    except ValueError:
        return peer.lower().rstrip(".") == "localhost"


def _require_secure_remote(request: Request) -> None:
    """Do not send pairing/session credentials over cleartext remote HTTP."""
    if not _is_loopback_peer(request) and request.url.scheme != "https":
        raise HTTPException(status_code=403, detail="远程设备会话必须通过 HTTPS 传输")


def _b64url_json(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _validate_base_url(value: str, env_name: str) -> str:
    normalized = value.strip().rstrip("/")
    parsed = urlsplit(normalized)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"{env_name} must be an origin-only http(s) base URL without credentials, path, query, or fragment")
    parsed.port  # Validate malformed port numbers.
    if parsed.scheme == "http":
        hostname = parsed.hostname.lower().rstrip(".")
        local_http = hostname == "localhost"
        try:
            address = ipaddress.ip_address(hostname.split("%", 1)[0])
            local_http = local_http or address.is_loopback or bool(
                address.version == 6 and address.ipv4_mapped and address.ipv4_mapped.is_loopback
            )
        except ValueError:
            pass
        if not local_http:
            raise ValueError(f"{env_name} must use HTTPS except for localhost/loopback tests")
    return normalized


def _configured_pairing_urls() -> tuple[str | None, str | None]:
    frontend_value = os.environ.get("REMOTE_CONTROL_PUBLIC_BASE_URL", "").strip()
    api_value = os.environ.get("REMOTE_CONTROL_API_BASE_URL", "").strip()
    frontend_base = _validate_base_url(frontend_value, "REMOTE_CONTROL_PUBLIC_BASE_URL") if frontend_value else None
    api_base = _validate_base_url(api_value, "REMOTE_CONTROL_API_BASE_URL") if api_value else frontend_base
    return frontend_base, api_base


def _pairing_qr_payload(challenge_id: str, pairing_code: str) -> str:
    """Encode pairing data in a client-side fragment, never in a request query."""
    frontend_base, api_base = _configured_pairing_urls()
    claim = {"v": 1, "challenge_id": challenge_id, "pairing_code": pairing_code}
    if api_base:
        claim["api_base_url"] = api_base
    data = _b64url_json(claim)
    if frontend_base:
        # The fragment is client-side only; the browser never sends it in HTTP.
        return f"{frontend_base}/#pair={data}"
    return f"EFANGO_PAIR_V1:{data}"


def _qr_data_url(payload: str) -> str:
    """Render a standards-based QR as SVG using the project's OpenCV runtime."""
    import cv2

    matrix = cv2.QRCodeEncoder_create().encode(payload)
    height, width = matrix.shape[:2]
    quiet_zone = 4
    path_parts = []
    # Coalesce each horizontal run of dark modules into one SVG rectangle.
    for y in range(height):
        x = 0
        while x < width:
            if int(matrix[y, x]) != 0:
                x += 1
                continue
            start = x
            while x < width and int(matrix[y, x]) == 0:
                x += 1
            path_parts.append(
                f"M{start + quiet_zone} {y + quiet_zone}h{x - start}v1h-{x - start}z"
            )
    dimension = max(width, height) + 2 * quiet_zone
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dimension} {dimension}" '
        f'width="{dimension * 8}" height="{dimension * 8}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#fff"/>'
        f'<path d="{"".join(path_parts)}" fill="#000"/></svg>'
    ).encode("utf-8")
    encoded = base64.b64encode(svg).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _device_session_response(result) -> dict:
    now_epoch = int(time.time())
    return {
        "device": {
            "id": result.device_id,
            "label": result.label,
            "case_ids": list(result.case_ids),
            "scopes": list(result.scopes),
            "created_at": result.created_at,
        },
        "access_token": result.access_token,
        "refresh_token": result.refresh_token,
        "token_type": result.token_type,
        "token_expires_at": result.token_expires_at,
        "refresh_expires_at": result.refresh_token_expires_at,
        "access_expires_in_seconds": max(0, result.token_expires_at - now_epoch),
        "refresh_expires_in_seconds": max(0, result.refresh_token_expires_at - now_epoch),
    }


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, separator, credential = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not credential.strip():
        return None
    # Never accept credentials from URL parameters or alternate headers.
    return credential.strip()


@router.post("/challenges")
def create_challenge(body: PairingChallengeRequest, request: Request) -> dict:
    _require_loopback_owner(request)
    try:
        frontend_base, api_base = _configured_pairing_urls()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if frontend_base or api_base:
        requested_scopes = body.scopes
        has_case_scopes = requested_scopes is None or any(
            scope.strip() != "device:heartbeat" for scope in requested_scopes
        )
        if not body.case_ids or not has_case_scopes:
            raise HTTPException(status_code=422, detail="远程配对必须明确绑定案卷和案卷操作权限")
    try:
        with open_session() as db:
            result = create_pairing_challenge(db, case_ids=body.case_ids, scopes=body.scopes)
    except PairingConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except UnknownCase as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidPairingRequest as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    qr_payload = _pairing_qr_payload(result.challenge_id, result.pairing_code)
    try:
        qr_data_url = _qr_data_url(qr_payload)
    except Exception as exc:
        # OpenCV is a required backend dependency; fail closed rather than
        # return a QR UI that cannot actually be scanned.
        raise HTTPException(status_code=503, detail="无法生成设备配对二维码") from exc
    return {
        "challenge_id": result.challenge_id,
        "pairing_code": result.pairing_code,
        "qr_payload": qr_payload,
        "qr_data_url": qr_data_url,
        "created_at": result.created_at,
        "expires_at": result.expires_at,
        "expires_in_seconds": PAIRING_CODE_TTL_SECONDS,
        "case_ids": list(result.case_ids),
        "scopes": list(result.scopes),
    }


@router.get("/challenges/{challenge_id}")
def challenge_status(challenge_id: str, request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        result = get_pairing_challenge_status(db, challenge_id)
    if result is None:
        raise HTTPException(status_code=404, detail="配对请求不存在")
    return result


@router.post("/exchange")
def exchange_code(body: PairingExchangeRequest, request: Request) -> dict:
    """Publicly reachable one-time exchange; challenge creation remains local."""
    _require_secure_remote(request)
    try:
        with open_session() as db:
            result = exchange_pairing_code(
                db,
                challenge_id=body.challenge_id,
                pairing_code=body.pairing_code,
                label=body.label,
            )
    except PairingConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InvalidPairingCode as exc:
        raise HTTPException(status_code=400, detail="配对码无效或已过期") from exc
    except UnknownCase as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidPairingRequest as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _device_session_response(result)


@router.post("/refresh")
def refresh_session(body: PairingRefreshRequest, request: Request) -> dict:
    """Rotate both credentials using a refresh token carried only in JSON body."""
    _require_secure_remote(request)
    with open_session() as db:
        result = refresh_device_session(db, body.refresh_token)
    if result is None:
        raise HTTPException(status_code=401, detail="设备会话已失效，请重新配对")
    return _device_session_response(result)


@router.post("/heartbeat")
def heartbeat(request: Request, authorization: str | None = Header(default=None)) -> dict:
    _require_secure_remote(request)
    token = _bearer_token(authorization)
    if token is None:
        raise HTTPException(status_code=401, detail="缺少设备访问令牌")
    with open_session() as db:
        result = record_device_heartbeat(db, token)
    if result is None:
        raise HTTPException(status_code=401, detail="设备令牌无效、过期或已撤销")
    return result


@router.get("/devices")
def devices(request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        return {"devices": list_paired_devices(db)}


@router.post("/devices/{device_id}/revoke")
def revoke_device(device_id: str, request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        try:
            return revoke_paired_device(db, device_id)
        except UnknownDevice as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/diagnostics")
def pairing_diagnostics(request: Request) -> dict:
    """Check owner-side pairing settings without disclosing secrets or contacting a proxy."""
    _require_loopback_owner(request)

    def configured_url(name: str) -> tuple[str | None, bool]:
        raw = os.environ.get(name, "").strip()
        if not raw:
            return None, False
        try:
            parsed = urlsplit(_validate_base_url(raw, name))
        except (ValueError, PairingConfigurationError):
            return None, False
        return parsed.hostname, parsed.scheme == "https"

    frontend_host, frontend_tls = configured_url("REMOTE_CONTROL_PUBLIC_BASE_URL")
    api_host, api_tls = configured_url("REMOTE_CONTROL_API_BASE_URL")
    if not os.environ.get("REMOTE_CONTROL_API_BASE_URL", "").strip():
        api_host, api_tls = frontend_host, frontend_tls
    proxy_raw = [value.strip() for value in os.environ.get("REMOTE_CONTROL_TRUSTED_PROXY_IPS", "").split(",") if value.strip()]
    proxy_valid = bool(proxy_raw)
    for item in proxy_raw:
        try:
            network = ipaddress.ip_network(item, strict=False)
            proxy_valid = proxy_valid and network.prefixlen > 0
        except ValueError:
            proxy_valid = False
    options = [value.strip() for value in os.environ.get("REMOTE_CONTROL_ALLOWED_HOSTS", "").split(",") if value.strip()]
    explicit_hosts = set()
    for item in options:
        try:
            host = urlsplit(item if "://" in item else "//" + item).hostname
        except ValueError:
            host = None
        if host:
            explicit_hosts.add(host.lower().rstrip("."))
    candidates = {host.lower().rstrip(".") for host in (frontend_host, api_host) if host}
    origins = [value.strip() for value in os.environ.get("REMOTE_CONTROL_ALLOWED_ORIGINS", "").split(",") if value.strip()]
    bad_origins = []
    for origin in origins:
        try:
            normalized = urlsplit(origin)
            if (normalized.scheme != "https" or not normalized.hostname or normalized.username is not None
                or normalized.path not in ("", "/") or normalized.query or normalized.fragment):
                bad_origins.append(origin)
        except ValueError:
            bad_origins.append(origin)
    secret_ok = len(os.environ.get("DEVICE_PAIRING_SECRET", "").strip().encode("utf-8")) >= 32
    checks = [
        {"key": "https", "ok": frontend_tls and api_tls, "detail": "前端和 API 公共地址须使用 HTTPS。"},
        {"key": "hosts", "ok": bool(candidates) and (not options or candidates <= explicit_hosts),
         "detail": "前端/API 主机须与允许的 Host 匹配。未填写自定义列表时，从公共地址派生。"},
        {"key": "origins", "ok": bool(frontend_host) and not bad_origins,
         "detail": "Origin 使用精确 HTTPS 来源。同源部署从前端公共地址派生。"},
        {"key": "trusted_proxies", "ok": proxy_valid, "detail": "登记实际反代的 IP 或 CIDR，避免全网段。"},
        {"key": "pairing_secret", "ok": secret_ok, "detail": "设备配对密钥须至少 32 字节，并跨重启保持一致。"},
    ]
    return {
        "configuration_ready": all(check["ok"] for check in checks),
        "checks": checks,
        "public_proxy_live_check": "unverified",
        "templates": {
            "caddy": "https://legal.example.com {\n  handle /api/* {\n    reverse_proxy 127.0.0.1:8000\n  }\n  handle {\n    reverse_proxy 127.0.0.1:3000\n  }\n}",
            "tailscale_serve": "tailscale serve --bg http://127.0.0.1:8088\n# 8088 示例指仅监听回环、同时转发 /api 与前端的网关。",
            "cloudflare_tunnel": "ingress:\n  - hostname: legal.example.com\n    service: http://127.0.0.1:8088\n  - service: http_status:404\n# 8088 示例指仅监听回环、同时转发 /api 与前端的网关。",
        },
    }
