"""SQLite engine. The URL is read when the engine is created so tests can isolate files."""

from __future__ import annotations

from sqlalchemy import inspect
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
        # Concurrent specialist workers share SQLite in local installs. Give short
        # write transactions time to serialize instead of failing immediately.
        connect_args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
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
    from app import models_notifications  # noqa: F401
    from app import models_artifacts  # noqa: F401
    from app import models_computers, models_connectors, models_pairing, models_routine_runs, models_shared_bridge  # noqa: F401

    url = get_settings().resolved_database_url
    if url.startswith("sqlite:///"):
        path = url.replace("sqlite:///", "", 1)
        parent = path.rsplit("/", 1)[0]
        if parent:
            import os

            os.makedirs(parent, exist_ok=True)
    SQLModel.metadata.create_all(get_engine())
    _ensure_sqlite_columns()
    _ensure_model_columns()
    _ensure_connector_columns()
    _ensure_case_platform_columns()
    _ensure_litigation_columns()


def _ensure_case_platform_columns() -> None:
    from sqlalchemy import text
    from app.practice_areas import PRACTICE_AREAS, roles_for_area

    engine = get_engine()
    definitions = {
        "practice_area": "VARCHAR NOT NULL DEFAULT ''",
        "party_role": "VARCHAR NOT NULL DEFAULT ''",
        "procedural_stage": "VARCHAR NOT NULL DEFAULT ''",
        "analysis_inputs": "JSON",
    }
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        columns = {entry["name"] for entry in inspect(conn).get_columns("case")}
        for name, definition in definitions.items():
            if name not in columns:
                conn.exec_driver_sql(f'ALTER TABLE "case" ADD COLUMN "{name}" {definition}')
        if "practice_area" not in columns:
            for area in PRACTICE_AREAS.values():
                for case_type in sorted(area.case_types):
                    conn.execute(text(
                        'UPDATE "case" SET practice_area = :area, party_role = :role WHERE case_type = :kind'
                    ), {"area": area.slug, "role": roles_for_area(area.slug)[0], "kind": case_type})


def _ensure_litigation_columns() -> None:
    engine = get_engine()
    definitions = {
        "case": {"procedure_profile": "JSON", "dispute_tags": "JSON"},
        "evidence": {"document_role": "VARCHAR NOT NULL DEFAULT 'own_material'", "probative_review": "JSON"},
        "strategyrule": {
            "practice_area": "VARCHAR NOT NULL DEFAULT 'labor_dispute'",
            "region_code": "VARCHAR NOT NULL DEFAULT 'UNSET'", "dispute_tags": "JSON",
        },
        "agentmemory": {"scope": "VARCHAR NOT NULL DEFAULT 'case'"},
        "botcomputer": {"desktop_control": "VARCHAR NOT NULL DEFAULT 'bot'"},
        "connector_tool": {"requires_write_approval": "BOOLEAN NOT NULL DEFAULT FALSE"},
        "notificationdelivery": {
            "attempts": "INTEGER NOT NULL DEFAULT 1", "deadline": "BOOLEAN NOT NULL DEFAULT FALSE",
            "last_error": "VARCHAR", "updated_at": "VARCHAR NOT NULL DEFAULT ''",
        },
    }
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        for table, additions in definitions.items():
            columns = {entry["name"] for entry in inspect(conn).get_columns(table)}
            for name, definition in additions.items():
                if name not in columns:
                    conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {definition}')


def _ensure_connector_columns() -> None:
    """Add persisted stdio registration fields to existing connector tables."""
    engine = get_engine()
    table = "connector_server"
    if table not in inspect(engine).get_table_names():
        return
    columns = {item["name"] for item in inspect(engine).get_columns(table)}
    additions = {
        "stdio_command": "VARCHAR",
        "stdio_case_view": "BOOLEAN NOT NULL DEFAULT FALSE",
        "stdio_args_ciphertext": "VARCHAR",
        "stdio_env_names": "JSON",
    }
    with engine.begin() as conn:
        for name, definition in additions.items():
            if name not in columns:
                conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {definition}')


def _ensure_sqlite_columns() -> None:
    from app.models import BotGroup, BotRoutine, LegalCitation

    engine = get_engine()
    if not str(engine.url).startswith("sqlite"):
        return
    with engine.begin() as conn:
        tables = {row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")}
        if "case" not in tables:
            return
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info('case')")}
        case_review_columns = {
            "lawyer_review_status": "VARCHAR NOT NULL DEFAULT 'not_reviewed'",
            "lawyer_review_reviewer_name": "VARCHAR",
            "lawyer_review_license_number": "VARCHAR",
            "lawyer_review_outcome": "VARCHAR",
            "lawyer_review_notes": "VARCHAR",
            "lawyer_reviewed_at": "VARCHAR",
            "lawyer_review_document_hash": "VARCHAR",
        }
        for column_name, definition in case_review_columns.items():
            if column_name not in columns:
                conn.exec_driver_sql(f'ALTER TABLE "case" ADD COLUMN "{column_name}" {definition}')
        if "wait_batch_id" not in columns:
            conn.exec_driver_sql("ALTER TABLE \"case\" ADD COLUMN wait_batch_id VARCHAR NOT NULL DEFAULT ''")
        if "case_type" not in columns:
            conn.exec_driver_sql("ALTER TABLE \"case\" ADD COLUMN case_type VARCHAR NOT NULL DEFAULT 'wage_arrears'")
        if "region_code" not in columns:
            conn.exec_driver_sql("ALTER TABLE \"case\" ADD COLUMN region_code VARCHAR NOT NULL DEFAULT 'UNSET'")
        if "region_reanalysis_required" not in columns:
            conn.exec_driver_sql(
                "ALTER TABLE \"case\" ADD COLUMN region_reanalysis_required BOOLEAN NOT NULL DEFAULT 0"
            )
        group_table = BotGroup.__tablename__
        if group_table in tables:
            group_columns = {
                row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{group_table}")')
            }
            if "created_by_name" not in group_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{group_table}" ADD COLUMN created_by_name VARCHAR NOT NULL DEFAULT \'\''
                )
            if "generation" not in group_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{group_table}" ADD COLUMN generation INTEGER NOT NULL DEFAULT 0'
                )
            if "reply_mode" not in group_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{group_table}" ADD COLUMN reply_mode VARCHAR NOT NULL DEFAULT \'roundtable\''
                )
        citation_table = LegalCitation.__tablename__
        if citation_table in tables:
            citation_columns = {
                row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{citation_table}")')
            }
            if "region_code" not in citation_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{citation_table}" ADD COLUMN region_code VARCHAR NOT NULL DEFAULT \'UNSET\''
                )
        routine_table = BotRoutine.__tablename__
        if routine_table in tables:
            routine_columns = {
                row[1]
                for row in conn.exec_driver_sql(f'PRAGMA table_info("{routine_table}")')
            }
            if "last_status" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN last_status VARCHAR')
            if "last_error" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN last_error VARCHAR')
            if "title" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN title VARCHAR')
            if "prompt" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN prompt VARCHAR')
            if "last_output" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN last_output VARCHAR')
            if "running_since" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN running_since VARCHAR')
            if "run_claim_token" not in routine_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{routine_table}" ADD COLUMN run_claim_token VARCHAR')


def _ensure_model_columns() -> None:
    """Add additive workflow, jurisdiction, and lawyer-review columns to existing databases."""
    from app.models import BotGroup, BotRoutine, Case, LegalCitation

    engine = get_engine()
    if engine.dialect.name == "sqlite":
        return
    table = BotRoutine.__tablename__
    if table not in inspect(engine).get_table_names():
        return
    columns = {item["name"] for item in inspect(engine).get_columns(table)}
    with engine.begin() as conn:
        if "last_status" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN last_status VARCHAR')
        if "last_error" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN last_error VARCHAR')
        if "title" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN title VARCHAR')
        if "prompt" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN prompt VARCHAR')
        if "last_output" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN last_output VARCHAR')
        if "running_since" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN running_since VARCHAR')
        if "run_claim_token" not in columns:
            conn.exec_driver_sql(f'ALTER TABLE "{table}" ADD COLUMN run_claim_token VARCHAR')
    case_table = Case.__tablename__
    if case_table not in inspect(engine).get_table_names():
        return
    case_columns = {item["name"] for item in inspect(engine).get_columns(case_table)}
    with engine.begin() as conn:
        if "region_code" not in case_columns:
            conn.exec_driver_sql(f'ALTER TABLE "{case_table}" ADD COLUMN region_code VARCHAR NOT NULL DEFAULT \'UNSET\'')
        if "region_reanalysis_required" not in case_columns:
            conn.exec_driver_sql(
                f'ALTER TABLE "{case_table}" ADD COLUMN region_reanalysis_required BOOLEAN NOT NULL DEFAULT FALSE'
            )
        if "lawyer_review_status" not in case_columns:
            conn.exec_driver_sql(
                f'ALTER TABLE "{case_table}" ADD COLUMN lawyer_review_status VARCHAR NOT NULL DEFAULT \'not_reviewed\''
            )
        for column_name in (
            "lawyer_review_reviewer_name",
            "lawyer_review_license_number",
            "lawyer_review_outcome",
            "lawyer_review_notes",
            "lawyer_reviewed_at",
            "lawyer_review_document_hash",
        ):
            if column_name not in case_columns:
                conn.exec_driver_sql(f'ALTER TABLE "{case_table}" ADD COLUMN "{column_name}" VARCHAR')
    citation_table = LegalCitation.__tablename__
    if citation_table not in inspect(engine).get_table_names():
        return
    citation_columns = {item["name"] for item in inspect(engine).get_columns(citation_table)}
    if "region_code" not in citation_columns:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                f'ALTER TABLE "{citation_table}" ADD COLUMN region_code VARCHAR NOT NULL DEFAULT \'UNSET\''
            )
    group_table = BotGroup.__tablename__
    if group_table in inspect(engine).get_table_names():
        group_columns = {item["name"] for item in inspect(engine).get_columns(group_table)}
        with engine.begin() as conn:
            if "created_by_name" not in group_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{group_table}" ADD COLUMN created_by_name VARCHAR NOT NULL DEFAULT \'\''
                )
            if "generation" not in group_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{group_table}" ADD COLUMN generation INTEGER NOT NULL DEFAULT 0'
                )
            if "reply_mode" not in group_columns:
                conn.exec_driver_sql(
                    f'ALTER TABLE "{group_table}" ADD COLUMN reply_mode VARCHAR NOT NULL DEFAULT \'roundtable\''
                )


def session() -> Session:
    db = Session(get_engine(), expire_on_commit=False)
    return db
