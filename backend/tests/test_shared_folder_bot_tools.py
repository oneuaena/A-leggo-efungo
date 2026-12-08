"""Agent file tools stay inside a live case+Bot browser bridge."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import select

from app.agents.base import RunContext
from app.agents.loop import run_model_loop, tool_schemas
from app.db import session as open_session
from app.models import AgentTask, Case
from app.models_computers import BotComputer
from app.models_shared_bridge import BotSharedFileOperation
from app.llm_client import LLMClient, LLMTurn, ToolCall
from app.services.bot_computer_runtime import (
    BubblewrapDriver,
    ComputerRuntimeError,
    DockerDriver,
    MAX_SHARED_TRANSFER_BYTES,
    _Capture,
)
from app.services.shared_folder_bridge import SharedBridgeError, _validate_operation_result, normalize_shared_path
from app.services.roster import ensure_builtins, resolve_definition
from app.tools.registry import ToolContext, execute_tool
from tests.harness import running_app


SHARED_TOOL_NAMES = {
    "computer_shared_list",
    "computer_shared_import",
    "computer_shared_export",
}


def test_shared_bridge_rejects_control_characters_in_paths_and_names():
    for path in ("folder/line\nbreak.txt", "folder/delete\x7f.txt", "folder/c1\x85.txt"):
        with pytest.raises(SharedBridgeError):
            normalize_shared_path(path)
    row = BotSharedFileOperation(
        id="list-control-check",
        bridge_session_id="bridge-control-check",
        case_id="case-control-check",
        bot_slug="research",
        operation="list",
        path="",
        deadline_at="2099-01-01T00:00:00+00:00",
    )
    with pytest.raises(SharedBridgeError):
        _validate_operation_result(
            row,
            {"entries": [{"name": "bad\x7fname.txt", "kind": "file", "size_bytes": 1}]},
        )


def test_local_workspace_binary_round_trip_at_10_mib_and_entry_limit(tmp_path, monkeypatch):
    from app.services import bot_computer_runtime as computer_runtime_service

    driver = BubblewrapDriver(tmp_path / "scoped-workspaces")
    row = BotComputer(
        id="computer-binary",
        case_id="case-binary",
        bot_slug="research",
        generation=1,
        status="running",
    )
    content = bytes(range(256)) * (MAX_SHARED_TRANSFER_BYTES // 256)
    metadata = driver.write_file_bytes(row, "imports/scan.bin", content)
    assert metadata["size_bytes"] == MAX_SHARED_TRANSFER_BYTES
    assert driver.read_file_bytes(row, "imports/scan.bin") == content
    with pytest.raises(ComputerRuntimeError):
        driver.write_file_bytes(row, "imports/too-large.bin", content + b"x")

    limited_root = tmp_path / "entry-limited"
    limited = BubblewrapDriver(limited_root)
    monkeypatch.setattr(computer_runtime_service, "MAX_WORKSPACE_ENTRIES", 2)
    with pytest.raises(ComputerRuntimeError):
        limited.write_file_bytes(row, "a/b/too-many.bin", b"x")
    workspace = limited.workspace_path(row)
    assert not (workspace / "a").exists()


def test_docker_file_payload_uses_bounded_stdin_not_argv(monkeypatch):
    driver = DockerDriver(image="python:3.12-alpine")
    driver.binary = "/mock/docker"
    monkeypatch.setattr(driver, "_state", lambda _row: "running")
    seen: dict[str, object] = {}

    def fake_run(*args, **kwargs):
        seen["args"] = args
        seen.update(kwargs)
        return _Capture(0, False, '{"ok":true,"result":{"file":{"size_bytes":10485760}}}', "", False, False, 1)

    monkeypatch.setattr(driver, "_run", fake_run)
    row = BotComputer(
        id="computer-docker",
        case_id="case-docker",
        bot_slug="research",
        container_name="bot-container",
        status="running",
    )
    content = b"x" * MAX_SHARED_TRANSFER_BYTES
    result = driver._file_action_bytes(
        row,
        {
            "op": "write_bytes",
            "path": "imports/large.bin",
            "content_b64": base64.b64encode(content).decode("ascii"),
        },
    )
    args = seen["args"]
    assert result["file"]["size_bytes"] == MAX_SHARED_TRANSFER_BYTES
    assert "-i" in args and args[-1] == "-"
    assert not any(isinstance(arg, str) and len(arg) > 16_384 for arg in args)
    assert isinstance(seen["stdin_data"], bytes)
    assert len(seen["stdin_data"]) > MAX_SHARED_TRANSFER_BYTES


async def _create_case_and_bots(client, title: str, *names: str) -> tuple[str, list[str]]:
    response = await client.post("/api/cases", json={"title": title, "summary": ""})
    assert response.status_code == 200, response.text
    case_id = response.json()["id"]
    slugs = []
    for name in names:
        created = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": name,
                "role": "共享文件测试 Bot",
                "mandate": "只在用户当前授权的浏览器目录中传输文件。",
                "tool_allowlist": [],
            },
        )
        assert created.status_code == 200, created.text
        slugs.append(created.json()["slug"])
    return case_id, slugs


def _run_context(db, case_id: str, bot_slug: str, task_id: str) -> RunContext:
    ensure_builtins(db)
    case = db.get(Case, case_id)
    definition = resolve_definition(db, case_id, bot_slug)
    assert case is not None and definition is not None
    task = AgentTask(
        id=task_id,
        case_id=case_id,
        agent_id=bot_slug,
        task_kind="legal_research",
        status="running",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return RunContext(db, case, task, definition, lambda _task_id: None)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _next_operation(client, base: str, token: str) -> dict:
    for _ in range(200):
        response = await client.get(f"{base}/operations/next", headers=_auth(token))
        assert response.status_code == 200, response.text
        operation = response.json()["operation"]
        if operation is not None:
            return operation
        await asyncio.sleep(0.015)
    pytest.fail("Bot shared-folder operation was not queued")


@pytest.mark.asyncio
async def test_shared_tools_require_enabled_computer_and_live_scoped_bridge(tmp_path):
    async with running_app(tmp_path / "shared-tools-schema.db") as client:
        case_id, (bot_a, bot_b) = await _create_case_and_bots(client, "Bridge schema", "A", "B")
        with open_session() as db:
            for slug in (bot_a, bot_b):
                db.add(
                    BotComputer(
                        id=f"computer-{slug}",
                        case_id=case_id,
                        bot_slug=slug,
                        driver="bwrap",
                        runtime_mode="isolated-per-command",
                        status="running",
                        tools_enabled=True,
                    )
                )
            db.commit()
            ctx_a = _run_context(db, case_id, bot_a, f"schema-a-{case_id}")
            ctx_b = _run_context(db, case_id, bot_b, f"schema-b-{case_id}")
            assert SHARED_TOOL_NAMES.isdisjoint(
                {tool["function"]["name"] for tool in tool_schemas(ctx_a, {})}
            )

        base_a = f"/api/cases/{case_id}/bots/{bot_a}/computer/shared"
        connected = await client.post(f"{base_a}/connect", json={})
        assert connected.status_code == 200, connected.text

        with open_session() as db:
            ctx_a = _run_context(db, case_id, bot_a, f"schema-live-a-{case_id}")
            ctx_b = _run_context(db, case_id, bot_b, f"schema-live-b-{case_id}")
            names_a = {tool["function"]["name"] for tool in tool_schemas(ctx_a, {})}
            names_b = {tool["function"]["name"] for tool in tool_schemas(ctx_b, {})}
            assert SHARED_TOOL_NAMES <= names_a
            assert SHARED_TOOL_NAMES.isdisjoint(names_b)

        disconnected = await client.post(
            f"{base_a}/disconnect", headers=_auth(connected.json()["token"])
        )
        assert disconnected.status_code == 200, disconnected.text
        with open_session() as db:
            ctx_a = _run_context(db, case_id, bot_a, f"schema-revoked-a-{case_id}")
            assert SHARED_TOOL_NAMES.isdisjoint(
                {tool["function"]["name"] for tool in tool_schemas(ctx_a, {})}
            )


@pytest.mark.asyncio
async def test_computer_tool_wait_runs_outside_agent_event_loop(tmp_path, monkeypatch):
    async with running_app(tmp_path / "shared-tools-thread.db") as client:
        case_id, (bot_slug,) = await _create_case_and_bots(client, "Threaded bridge", "Threaded Bot")
        with open_session() as db:
            db.add(
                BotComputer(
                    id="computer-threaded",
                    case_id=case_id,
                    bot_slug=bot_slug,
                    driver="bwrap",
                    runtime_mode="isolated-per-command",
                    status="running",
                    tools_enabled=True,
                )
            )
            db.commit()
        base = f"/api/cases/{case_id}/bots/{bot_slug}/computer/shared"
        connected = await client.post(f"{base}/connect", json={})
        assert connected.status_code == 200, connected.text

        worker_threads: list[int] = []
        tool_names_seen: set[str] = set()
        calls = 0

        async def fake_complete(self, messages, **kwargs):
            nonlocal calls
            del self, messages
            calls += 1
            if calls == 1:
                tool_names_seen.update(
                    item["function"]["name"] for item in kwargs.get("tools", [])
                )
                return LLMTurn(
                    tool_calls=[
                        ToolCall(
                            id="shared-list",
                            name="computer_shared_list",
                            arguments={"shared_path": ""},
                        )
                    ]
                )
            return LLMTurn(content='{"sources": []}')

        monkeypatch.setattr(LLMClient, "complete_with_tools", fake_complete)
        with open_session() as db:
            ctx = _run_context(db, case_id, bot_slug, f"threaded-task-{case_id}")
            ctx.tools.call = lambda name, **_args: (worker_threads.append(threading.get_ident()) or {"ok": True})
            event_loop_thread = threading.get_ident()
            answer = await run_model_loop(ctx, {})

        assert answer == {"sources": []}
        assert SHARED_TOOL_NAMES <= tool_names_seen
        assert worker_threads and worker_threads[0] != event_loop_thread


@pytest.mark.asyncio
async def test_shared_tool_import_export_binary_round_trip_and_scope_isolation(tmp_path, monkeypatch):
    async with running_app(tmp_path / "shared-tools-roundtrip.db") as client:
        case_id, (bot_a, bot_b) = await _create_case_and_bots(client, "Bridge transfer", "A", "B")
        for slug in (bot_a, bot_b):
            with open_session() as db:
                db.add(
                    BotComputer(
                        id=f"computer-{slug}",
                        case_id=case_id,
                        bot_slug=slug,
                        driver="bwrap",
                        runtime_mode="isolated-per-command",
                        status="running",
                        tools_enabled=True,
                    )
                )
                db.commit()

        base_a = f"/api/cases/{case_id}/bots/{bot_a}/computer/shared"
        base_b = f"/api/cases/{case_id}/bots/{bot_b}/computer/shared"
        bridge_a = await client.post(f"{base_a}/connect", json={})
        bridge_b = await client.post(f"{base_b}/connect", json={})
        assert bridge_a.status_code == bridge_b.status_code == 200
        token_a = bridge_a.json()["token"]
        token_b = bridge_b.json()["token"]

        class MemoryRuntime:
            files: dict[tuple[str, str, str], bytes] = {}

            def require_bot_tool_access(self, db, case, bot):
                row = db.exec(
                    select(BotComputer).where(
                        BotComputer.case_id == case,
                        BotComputer.bot_slug == bot,
                    )
                ).first()
                if row is None or row.status != "running" or not row.tools_enabled:
                    raise RuntimeError("computer access denied")
                return row

            def write_file_bytes_for_bot(self, db, case, bot, path, data):
                self.require_bot_tool_access(db, case, bot)
                if path.startswith("/") or ".." in path.split("/") or len(data) > 10 * 1024 * 1024:
                    raise ValueError("invalid workspace write")
                import hashlib

                self.files[(case, bot, path)] = data
                return {"path": path, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

            def read_file_bytes_for_bot(self, db, case, bot, path):
                self.require_bot_tool_access(db, case, bot)
                if path.startswith("/") or ".." in path.split("/"):
                    raise ValueError("invalid workspace read")
                return self.files[(case, bot, path)]

        runtime = MemoryRuntime()
        from app.routers import bot_computers

        monkeypatch.setattr(bot_computers, "_RUNTIME", runtime)

        def call_tool(slug: str, name: str, arguments: dict) -> dict:
            with open_session() as db:
                ctx = ToolContext(
                    db,
                    case_id,
                    slug,
                    [],
                    lambda _task_id: None,
                    "legal_research",
                    slug,
                )
                return execute_tool(ctx, name, arguments)

        raw_file = bytes(range(256)) * (10 * 1024 * 1024 // 256)
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending_import = executor.submit(
                call_tool,
                bot_a,
                "computer_shared_import",
                {"shared_path": "incoming/scanned.bin", "workspace_path": "files/scanned.bin"},
            )
            other_bot_poll = await client.get(f"{base_b}/operations/next", headers=_auth(token_b))
            assert other_bot_poll.status_code == 200
            assert other_bot_poll.json()["operation"] is None
            import_operation = await _next_operation(client, base_a, token_a)
            assert import_operation["operation"] == "read"
            assert import_operation["path"] == "incoming/scanned.bin"
            complete_import = await client.post(
                f"{base_a}/operations/{import_operation['id']}/complete",
                headers=_auth(token_a),
                json={
                    "ok": True,
                    "result": {
                        "content_base64": base64.b64encode(raw_file).decode("ascii"),
                        "size_bytes": len(raw_file),
                    },
                },
            )
            assert complete_import.status_code == 200, complete_import.text
            imported = pending_import.result(timeout=3)

        assert imported["ok"] is True
        assert runtime.files[(case_id, bot_a, "files/scanned.bin")] == raw_file
        assert "content_base64" not in json.dumps(imported)
        assert (case_id, bot_b, "files/scanned.bin") not in runtime.files
        with open_session() as db:
            imported_operation = db.get(BotSharedFileOperation, import_operation["id"])
            assert imported_operation is not None
            assert imported_operation.result_json is None
            assert imported_operation.content_base64 is None

        denied_export = call_tool(
            bot_a,
            "computer_shared_export",
            {"workspace_path": "files/scanned.bin", "shared_path": "outgoing/scanned.bin"},
        )
        assert denied_export["ok"] is False
        assert "写入权限" in denied_export["error"]

        upgraded_bridge = await client.post(f"{base_a}/connect", json={"write_enabled": True})
        assert upgraded_bridge.status_code == 200, upgraded_bridge.text
        token_a = upgraded_bridge.json()["token"]

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending_export = executor.submit(
                call_tool,
                bot_a,
                "computer_shared_export",
                {"workspace_path": "files/scanned.bin", "shared_path": "outgoing/scanned.bin"},
            )
            export_operation = await _next_operation(client, base_a, token_a)
            assert export_operation["operation"] == "write"
            assert export_operation["path"] == "outgoing/scanned.bin"
            assert base64.b64decode(export_operation["content_base64"]) == raw_file
            complete_export = await client.post(
                f"{base_a}/operations/{export_operation['id']}/complete",
                headers=_auth(token_a),
                json={"ok": True, "result": {"written_bytes": len(raw_file)}},
            )
            assert complete_export.status_code == 200, complete_export.text
            exported = pending_export.result(timeout=3)

        assert exported["ok"] is True
        assert exported["size_bytes"] == len(raw_file)
        assert "content_base64" not in json.dumps(exported)
        with open_session() as db:
            exported_operation = db.get(BotSharedFileOperation, export_operation["id"])
            assert exported_operation is not None
            assert exported_operation.result_json is None
            assert exported_operation.content_base64 is None

        traversal = call_tool(
            bot_a,
            "computer_shared_import",
            {"shared_path": "../private.txt", "workspace_path": "files/no.txt"},
        )
        assert traversal["ok"] is False

        await client.post(f"{base_b}/disconnect", headers=_auth(token_b))
        missing_bridge = call_tool(bot_b, "computer_shared_list", {})
        assert missing_bridge["ok"] is False
        assert "共享目录" in missing_bridge["error"]
