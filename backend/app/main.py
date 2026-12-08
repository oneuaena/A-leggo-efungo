"""A-leggo Efango API."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.db import init_db, reset_engine, session as open_session
from app.event_engine import EventEngine
from app.message_bus import bind_loop, drain_notifications
from app.services.bot_features import ensure_builtin_skills, routine_worker
from app.services.shared_folder_bridge import sweep_expired_operation_payloads
from app.routers import (
    actions,
    agent_memory,
    artifact_versions,
    bot_computers,
    audit,
    bots,
    bot_features,
    bot_groups,
    connectors_runtime,
    cases,
    chat,
    deliverables,
    device_pairing,
    evidence,
    health,
    hearing,
    search,
    shared_folder_bridge,
    strategy,
    stream,
    team_packs,
    war_room,
)

logging.basicConfig(level=logging.INFO)


def _sweep_shared_folder_bridge_payloads() -> None:
    with open_session() as db:
        sweep_expired_operation_payloads(db)


async def _shared_folder_bridge_cleanup_worker() -> None:
    while True:
        await asyncio.to_thread(_sweep_shared_folder_bridge_payloads)
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with open_session() as db:
        ensure_builtin_skills(db)
    bind_loop(asyncio.get_running_loop())
    engine = EventEngine()
    app.state.engine = engine
    await engine.start()
    routine_task = asyncio.create_task(routine_worker(), name="bot-routine-worker")
    bridge_cleanup_task = asyncio.create_task(
        _shared_folder_bridge_cleanup_worker(), name="shared-folder-bridge-cleanup"
    )
    try:
        yield
    finally:
        routine_task.cancel()
        bridge_cleanup_task.cancel()
        try:
            await routine_task
        except asyncio.CancelledError:
            pass
        try:
            await bridge_cleanup_task
        except asyncio.CancelledError:
            pass
        await engine.stop()
        bind_loop(None)
        await drain_notifications()
        reset_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="A-leggo Efango", lifespan=lifespan)
    origins = [
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        f"http://127.0.0.1:{settings.frontend_port}",
        f"http://localhost:{settings.frontend_port}",
    ]
    frontend_base = os.environ.get("REMOTE_CONTROL_PUBLIC_BASE_URL", "").strip()
    api_base = os.environ.get("REMOTE_CONTROL_API_BASE_URL", "").strip()
    for value in (frontend_base, api_base):
        if value:
            try:
                parsed = urlsplit(value)
                if parsed.scheme and parsed.netloc:
                    origins.append(f"{parsed.scheme}://{parsed.netloc}")
            except ValueError:
                pass
    origins.extend(
        item.strip().rstrip("/")
        for item in os.environ.get("REMOTE_CONTROL_ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    )
    unique_origins = list(dict.fromkeys(origins))
    allowed_hostnames: set[str] = set()
    for value in (frontend_base, api_base):
        if value:
            try:
                hostname = urlsplit(value).hostname
            except ValueError:
                hostname = None
            if hostname:
                allowed_hostnames.add(hostname.lower().rstrip("."))
    for value in os.environ.get("REMOTE_CONTROL_ALLOWED_HOSTS", "").split(","):
        authority = value.strip()
        if authority:
            try:
                hostname = urlsplit(f"//{authority}").hostname
            except ValueError:
                hostname = None
            if hostname:
                allowed_hostnames.add(hostname.lower().rstrip("."))
    for origin in unique_origins:
        try:
            hostname = urlsplit(origin).hostname
        except ValueError:
            hostname = None
        if hostname and hostname not in {"127.0.0.1", "localhost"}:
            allowed_hostnames.add(hostname.lower().rstrip("."))
    remote_enabled = (
        os.environ.get("REMOTE_CONTROL_ENABLED", "").strip().lower() in {"1", "true", "yes"}
        or bool(frontend_base or api_base)
    )
    trusted_proxy_ips = {
        item.strip()
        for item in os.environ.get("REMOTE_CONTROL_TRUSTED_PROXY_IPS", "").split(",")
        if item.strip()
    }
    app.state.case_mutation_locks = {}
    app.add_middleware(
        CORSMiddleware,
        allow_origins=unique_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def require_local_client(request, call_next):
        peer = request.client.host if request.client is not None else ""
        if peer == "testclient" and os.environ.get("PYTEST_CURRENT_TEST"):
            return await call_next(request)

        def is_loopback_host(authority: str) -> bool:
            try:
                hostname = urlsplit(f"//{authority}").hostname
            except ValueError:
                return False
            if not hostname:
                return False
            if hostname.lower().rstrip(".") == "localhost":
                return True
            try:
                return ipaddress.ip_address(hostname.split("%", 1)[0]).is_loopback
            except ValueError:
                return False

        def is_loopback_peer(value: str) -> bool:
            try:
                peer_ip = ipaddress.ip_address(value.split("%", 1)[0])
                return peer_ip.is_loopback or bool(
                    peer_ip.version == 6 and peer_ip.ipv4_mapped and peer_ip.ipv4_mapped.is_loopback
                )
            except ValueError:
                return value.lower().rstrip(".") == "localhost"

        def authority_hostname(authority: str) -> str | None:
            try:
                value = urlsplit(f"//{authority}").hostname
            except ValueError:
                return None
            return value.lower().rstrip(".") if value else None

        def is_trusted_proxy(value: str) -> bool:
            try:
                peer_ip = ipaddress.ip_address(value.split("%", 1)[0])
            except ValueError:
                return False
            if peer_ip.version == 6 and peer_ip.ipv4_mapped:
                peer_ip = peer_ip.ipv4_mapped
            for candidate in trusted_proxy_ips:
                try:
                    network = ipaddress.ip_network(candidate, strict=False)
                    if peer_ip in network:
                        return True
                except ValueError:
                    continue
            return False

        forwarded_is_trusted = is_trusted_proxy(peer)
        raw_forwarded_host = request.headers.get("x-forwarded-host", "").strip()
        # Never trust client supplied X-Forwarded-Host values. When a configured
        # proxy is trusted, require one unambiguous authority; comma-separated
        # chains must be normalized by the proxy before they reach this app.
        forwarded_host = (
            raw_forwarded_host
            if forwarded_is_trusted and raw_forwarded_host and "," not in raw_forwarded_host
            else ""
        )
        host = request.headers.get("host", "")
        effective_authority = (
            forwarded_host
            if forwarded_host
            else host
        )
        effective_hostname = authority_hostname(effective_authority)
        is_local_request = is_loopback_peer(peer) and is_loopback_host(effective_authority)
        if forwarded_is_trusted and forwarded_host and not is_loopback_host(forwarded_host):
            is_local_request = False

        def remote_host_allowed() -> bool:
            return bool(effective_hostname and effective_hostname in allowed_hostnames)

        def origin_is_allowed() -> bool:
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            if origin is None and referer:
                try:
                    parsed_referer = urlsplit(referer)
                    origin = f"{parsed_referer.scheme}://{parsed_referer.netloc}"
                except ValueError:
                    origin = ""
            return origin is None or origin.rstrip("/") in unique_origins

        def external_scheme() -> str:
            scheme = request.url.scheme.lower()
            if forwarded_is_trusted:
                forwarded_proto = request.headers.get("x-forwarded-proto", "").strip().lower()
                if forwarded_proto in {"http", "https"} and "," not in forwarded_proto:
                    return forwarded_proto
            return scheme

        if request.method.upper() == "OPTIONS":
            if is_local_request or (remote_enabled and remote_host_allowed() and origin_is_allowed()):
                return await call_next(request)
            return JSONResponse(status_code=403, content={"detail": "跨站预检或非受信任 Host 已拒绝"})

        if is_local_request:
            if request.method.upper() not in {"GET", "HEAD"} and not origin_is_allowed():
                return JSONResponse(status_code=403, content={"detail": "跨站写入请求已拒绝"})
        else:
            if not remote_enabled or not remote_host_allowed():
                return JSONResponse(
                    status_code=403,
                    content={"detail": "远程访问未配置或 Host 不在允许列表中；请配置配对服务与 HTTPS 入口。"},
                )
            if external_scheme() != "https":
                return JSONResponse(status_code=403, content={"detail": "远程设备连接必须使用 HTTPS。"})

            path = request.url.path
            method = request.method.upper()
            is_pairing_session_route = method == "POST" and path in {
                "/api/pairing/exchange",
                "/api/pairing/refresh",
                "/api/pairing/heartbeat",
            }
            is_oauth_callback = method == "GET" and path == "/api/connectors/oauth/callback"
            # The OAuth provider redirects the user's browser from its own
            # origin. OAuth state is the callback's CSRF defense, so requiring
            # our frontend Origin here would reject valid authorization-code
            # redirects. All other remote routes remain origin restricted.
            if not is_oauth_callback and not origin_is_allowed():
                return JSONResponse(status_code=403, content={"detail": "请求来源不在远程允许列表中。"})
            if not is_pairing_session_route and not is_oauth_callback:
                path_parts = [part for part in path.split("/") if part]
                if len(path_parts) < 3 or path_parts[:2] != ["api", "cases"]:
                    return JSONResponse(status_code=403, content={"detail": "此远程路由未开放给已配对设备。"})
                case_id = path_parts[2]
                from app.services.device_pairing import required_device_scope, verify_device_token

                scope = required_device_scope(method, path)
                if not scope:
                    return JSONResponse(status_code=403, content={"detail": "此案卷操作未授权远程设备使用。"})
                authorization = request.headers.get("authorization", "")
                scheme, separator, token = authorization.partition(" ")
                if not separator or scheme.lower() != "bearer" or not token.strip():
                    return JSONResponse(status_code=401, content={"detail": "需要已配对设备令牌。"})
                with open_session() as db:
                    claims = verify_device_token(db, token.strip(), case_id=case_id, required_scope=scope)
                if claims is None:
                    return JSONResponse(status_code=401, content={"detail": "设备令牌已失效或无此案卷权限。"})
                request.state.paired_device_token = token.strip()
                request.state.paired_device_claims = claims

        path_parts = [part for part in request.url.path.split("/") if part]
        if len(path_parts) >= 3 and path_parts[:2] == ["api", "cases"]:
            case_id = path_parts[2]
            is_case_delete = request.method.upper() == "DELETE" and len(path_parts) == 3

            async def dispatch_case_request():
                if not is_case_delete:
                    from app.models import Case

                    with open_session() as db:
                        case = db.get(Case, case_id)
                        if case is not None and case.status == "deleting":
                            return JSONResponse(status_code=404, content={"detail": "案件不存在"})
                return await call_next(request)

            if request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
                locks = app.state.case_mutation_locks
                lock = locks.setdefault(case_id, asyncio.Lock())
                async with lock:
                    return await dispatch_case_request()
            return await dispatch_case_request()

        return await call_next(request)

    app.include_router(health.router)
    app.include_router(cases.router)
    app.include_router(chat.router)
    app.include_router(chat.bootstrap_router)
    app.include_router(evidence.router)
    app.include_router(actions.router)
    app.include_router(agent_memory.router)
    app.include_router(agent_memory.profile_router)
    app.include_router(artifact_versions.router)
    app.include_router(bot_computers.router)
    app.include_router(shared_folder_bridge.router)
    app.include_router(connectors_runtime.router)
    app.include_router(device_pairing.router)
    app.include_router(stream.router)
    app.include_router(audit.router)
    app.include_router(strategy.router)
    app.include_router(bots.router)
    app.include_router(bot_features.router)
    app.include_router(bot_groups.router)
    app.include_router(deliverables.router)
    app.include_router(war_room.router)
    app.include_router(search.router)
    from app.routers import litigation, notifications

    app.include_router(litigation.router)
    app.include_router(notifications.router)
    app.include_router(hearing.router)
    app.include_router(team_packs.router)
    return app


app = create_app()
