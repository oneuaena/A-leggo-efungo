"""A-leggo Efango API."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import init_db, reset_engine, session as open_session
from app.event_engine import EventEngine
from app.message_bus import bind_loop
from app.services.bot_features import ensure_builtin_skills, routine_worker
from app.routers import (
    actions,
    audit,
    bots,
    bot_features,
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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=unique_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router)
    app.include_router(cases.router)
    app.include_router(chat.router)
    app.include_router(chat.bootstrap_router)
    app.include_router(evidence.router)
    app.include_router(actions.router)
    app.include_router(stream.router)
    app.include_router(audit.router)
    app.include_router(strategy.router)
    app.include_router(bots.router)
    app.include_router(bot_features.router)
    app.include_router(deliverables.router)
    app.include_router(war_room.router)
    app.include_router(search.router)
    app.include_router(hearing.router)
    return app


app = create_app()
