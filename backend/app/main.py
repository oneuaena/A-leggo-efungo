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
from app.message_bus import bind_loop
from app.services.bot_features import ensure_builtin_skills, routine_worker
from app.routers import (
    actions,
    agent_memory,
    audit,
    bots,
    bot_features,
    bot_groups,
    cases,
    chat,
    deliverables,
    evidence,
    health,
    hearing,
    search,
    strategy,
    stream,
    war_room,
)

logging.basicConfig(level=logging.INFO)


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
    try:
        yield
    finally:
        routine_task.cancel()
        try:
            await routine_task
        except asyncio.CancelledError:
            pass
        await engine.stop()
        bind_loop(None)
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
    unique_origins = list(dict.fromkeys(origins))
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

        try:
            peer_ip = ipaddress.ip_address(peer.split("%", 1)[0])
            is_loopback = peer_ip.is_loopback or bool(
                peer_ip.version == 6 and peer_ip.ipv4_mapped and peer_ip.ipv4_mapped.is_loopback
            )
        except ValueError:
            is_loopback = peer.lower() == "localhost"
        if not is_loopback:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "此版本只允许本机访问；尚无登录和案卷隔离，不能通过局域网或公网提供服务。"
                    )
                },
            )

        if not is_loopback_host(request.headers.get("host", "")):
            return JSONResponse(status_code=403, content={"detail": "Host 必须是 localhost 或本机回环地址"})

        if request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            if origin is None and referer:
                try:
                    parsed_referer = urlsplit(referer)
                    origin = f"{parsed_referer.scheme}://{parsed_referer.netloc}"
                except ValueError:
                    origin = ""
            if origin is not None and origin.rstrip("/") not in unique_origins:
                return JSONResponse(status_code=403, content={"detail": "跨站写入请求已拒绝"})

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
    app.include_router(stream.router)
    app.include_router(audit.router)
    app.include_router(strategy.router)
    app.include_router(bots.router)
    app.include_router(bot_features.router)
    app.include_router(bot_groups.router)
    app.include_router(deliverables.router)
    app.include_router(war_room.router)
    app.include_router(search.router)
    app.include_router(hearing.router)
    return app


app = create_app()
