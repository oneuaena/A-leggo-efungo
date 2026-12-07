"""SQLite engine. The URL is read when the engine is created so tests can isolate files."""

from __future__ import annotations

from sqlalchemy.engine import Engine
from sqlmodel import SQLModel, Session, create_engine

from app.config import get_settings

_engine: Engine | None = None
_engine_url: str | None = None


def get_engine() -> Engine:
    global _engine, _engine_url
    url = get_settings().resolved_database_url
    if _engine is None or _engine_url != url:
        if _engine is not None:
            _engine.dispose()
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(url, connect_args=connect_args)
        _engine_url = url
    return _engine


def reset_engine() -> None:
    global _engine, _engine_url
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _engine_url = None


def init_db() -> None:
    from app import models  # noqa: F401

    url = get_settings().resolved_database_url
    if url.startswith("sqlite:///"):
        path = url.replace("sqlite:///", "", 1)
        parent = path.rsplit("/", 1)[0]
        if parent:
            import os

            os.makedirs(parent, exist_ok=True)
    SQLModel.metadata.create_all(get_engine())
    _ensure_sqlite_columns()


def _ensure_sqlite_columns() -> None:
    engine = get_engine()
    if not str(engine.url).startswith("sqlite"):
        return
    with engine.begin() as conn:
        tables = {row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")}
        if "case" not in tables:
            return
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info('case')")}
        if "wait_batch_id" not in columns:
            conn.exec_driver_sql("ALTER TABLE \"case\" ADD COLUMN wait_batch_id VARCHAR NOT NULL DEFAULT ''")
        if "case_type" not in columns:
            conn.exec_driver_sql("ALTER TABLE \"case\" ADD COLUMN case_type VARCHAR NOT NULL DEFAULT 'wage_arrears'")


def session() -> Session:
    db = Session(get_engine(), expire_on_commit=False)
    return db
