"""Per-case/Bot gating for computer and MCP agent tools."""

from __future__ import annotations

import json

import pytest
from sqlmodel import select
from cryptography.fernet import Fernet

from app.agents.base import RunContext
from app.agents.loop import tool_schemas
from app.db import session as open_session
from app.models import AgentTask, AuditLog, Case
from app.models_computers import BotComputer
from app.models_connectors import ConnectorApproval, ConnectorAssignment, ConnectorServer, ConnectorTool
from app.services.roster import ensure_builtins, resolve_definition
from app.tools.registry import ToolContext, execute_tool
from tests.harness import running_app


def _tool_names(schemas: list[dict]) -> set[str]:
    return {item["function"]["name"] for item in schemas}


async def _case_id(client, case_title: str) -> str:
    created = await client.post("/api/cases", json={"title": case_title, "summary": ""})
    assert created.status_code == 200, created.text
    return created.json()["id"]


def _context(db, case_id: str, slug: str, task_kind: str, task_id: str) -> RunContext:
    ensure_builtins(db)
    case = db.get(Case, case_id)
    definition = resolve_definition(db, case_id, slug)
    assert case is not None and definition is not None
    task = AgentTask(
        id=task_id,
        case_id=case_id,
        agent_id=slug,
        task_kind=task_kind,
        status="running",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return RunContext(db, case, task, definition, lambda _task_id: None)


@pytest.mark.asyncio
async def test_computer_tools_are_exposed_only_when_owner_enabled_and_task_allows(tmp_path):
    async with running_app(tmp_path / "computer-tools.db") as client:
        case_id = await _case_id(client, "computer tool gating")
        with open_session() as db:
            ctx = _context(db, case_id, "research", "legal_research", f"dynamic-legal-{case_id}")
            row = BotComputer(
                id="computer-research",
                case_id=case_id,
                bot_slug="research",
                driver="bwrap",
                runtime_mode="isolated-per-command",
                status="running",
                tools_enabled=False,
            )
            db.add(row)
            db.commit()

            names = _tool_names(tool_schemas(ctx, {}))
            computer_names = {
                "computer_exec",
                "computer_list_files",
                "computer_read_file",
                "computer_write_file",
                "computer_desktop_observe",
                "computer_desktop_action",
            }
            assert computer_names.isdisjoint(names)

            row.tools_enabled = True
            db.add(row)
            db.commit()
            enabled_names = _tool_names(tool_schemas(ctx, {}))
            assert computer_names <= enabled_names
            enabled_schemas = {
                item["function"]["name"]: item["function"] for item in tool_schemas(ctx, {})
            }
            assert enabled_schemas["computer_desktop_observe"]["parameters"]["required"] == []
            action_parameters = enabled_schemas["computer_desktop_action"]["parameters"]
            assert action_parameters["properties"]["tool_name"]["enum"] == [
                "click",
                "type_text",
                "press_key",
                "hotkey",
                "scroll",
            ]
            assert action_parameters["properties"]["arguments"]["type"] == "object"
            assert "出站目标未过滤" in enabled_schemas["computer_exec"]["description"]

            group_ctx = _context(db, case_id, "research", "group_reply", f"dynamic-group-{case_id}")
            gate_ctx = _context(db, case_id, "research", "efango_gate", f"dynamic-gate-{case_id}")
            assert computer_names.isdisjoint(_tool_names(tool_schemas(group_ctx, {})))
            assert computer_names.isdisjoint(_tool_names(tool_schemas(gate_ctx, {})))


@pytest.mark.asyncio
async def test_connector_tool_dispatch_rechecks_case_bot_task_and_redacts_arguments(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_CONNECTOR_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    async with running_app(tmp_path / "connector-tools.db") as client:
        case_id = await _case_id(client, "connector tool assignment")
        other_case_id = await _case_id(client, "separate connector case")
        with open_session() as db:
            ctx = _context(db, case_id, "research", "legal_research", f"dynamic-research-{case_id}")
            server = ConnectorServer(
                id="server-a",
                case_id=case_id,
                name="Test server",
                endpoint="https://mcp.example.test/mcp",
            )
            tool = ConnectorTool(
                id="tool-a",
                case_id=case_id,
                server_id=server.id,
                name="read_record",
                description="Read a record",
                input_schema={
                    "type": "object",
                    "properties": {
                        "record_id": {"type": "integer"},
                        "case_note": {"type": "string"},
                    },
                    "required": ["record_id", "case_note"],
                    "additionalProperties": False,
                },
            )
            db.add(server)
            db.add(tool)
            db.add(
                ConnectorAssignment(
                    id="assignment-a",
                    case_id=case_id,
                    bot_slug="research",
                    server_id=server.id,
                    tool_name=tool.name,
                    scope="read",
                    enabled=True,
                )
            )
            write_tool = ConnectorTool(
                id="tool-write",
                case_id=case_id,
                server_id=server.id,
                name="update_record",
                description="Update one record",
                input_schema={
                    "type": "object",
                    "properties": {
                        "record_id": {"type": "integer"},
                        "case_note": {"type": "string"},
                    },
                    "required": ["record_id", "case_note"],
                    "additionalProperties": False,
                },
            )
            db.add(write_tool)
            db.add(
                ConnectorAssignment(
                    id="assignment-write",
                    case_id=case_id,
                    bot_slug="research",
                    server_id=server.id,
                    tool_name=write_tool.name,
                    scope="write",
                    enabled=True,
                )
            )
            db.commit()

            tool_schema = next(
                item for item in tool_schemas(ctx, {}) if item["function"]["name"].startswith("connector_")
            )
            dynamic_name = tool_schema["function"]["name"]
            assert "untrusted metadata" in tool_schema["function"]["description"]
            assert tool_schema["function"]["parameters"] == tool.input_schema

            calls: list[tuple[str, str, str, dict]] = []

            def fake_invocation(db_session, bound_case_id, bot_slug, bound_server, bound_tool, arguments):
                del db_session
                calls.append((bound_case_id, bot_slug, bound_tool.name, arguments))
                return {"ok": True, "status": "succeeded", "result": {"record_id": arguments["record_id"]}}

            # Keep the real dispatcher and assignment checks; replace only the network call.
            monkeypatch.setattr("app.services.connectors_runtime._invoke_remote", fake_invocation)
            args = {"record_id": 7, "case_note": "do-not-log"}
            result = execute_tool(ctx.tools, dynamic_name, args)
            assert result["ok"] is True
            assert calls == [(case_id, "research", "read_record", args)]

            with open_session() as audit_db:
                audit_rows = audit_db.exec(
                    select(AuditLog).where(AuditLog.case_id == case_id, AuditLog.action == "tool_call")
                ).all()
            dynamic_audit = next(json.loads(row.payload_json) for row in audit_rows if dynamic_name in row.payload_json)
            assert "do-not-log" not in json.dumps(dynamic_audit)
            assert dynamic_audit["argument_values_redacted"] is True
            assert "case_note" in dynamic_audit["argument_names"]

            write_name = next(
                item["function"]["name"]
                for item in tool_schemas(ctx, {})
                if "update_record" in item["function"]["name"]
            )
            write_args = {"record_id": 9, "case_note": "approval-only-secret"}
            write_result = execute_tool(ctx.tools, write_name, write_args)
            assert write_result["ok"] is True
            assert write_result["status"] == "pending_approval"
            assert len(calls) == 1, "write-scoped MCP calls must not reach the remote server before approval"
            approvals = db.exec(
                select(ConnectorApproval).where(
                    ConnectorApproval.case_id == case_id,
                    ConnectorApproval.tool_name == "update_record",
                )
            ).all()
            assert len(approvals) == 1 and approvals[0].status == "pending"
            assert "approval-only-secret" not in approvals[0].arguments_ciphertext

            same_case_other_bot = _context(db, case_id, "evidence", "legal_research", f"dynamic-evidence-{case_id}")
            denied_bot = execute_tool(same_case_other_bot.tools, dynamic_name, args)
            assert denied_bot["ok"] is False
            assert len(calls) == 1

            other_case_ctx = _context(db, other_case_id, "research", "legal_research", f"dynamic-other-{other_case_id}")
            denied_case = execute_tool(other_case_ctx.tools, dynamic_name, args)
            assert denied_case["ok"] is False
            assert len(calls) == 1

            ctx.task.status = "cancelled"
            db.add(ctx.task)
            db.commit()
            stopped = execute_tool(ctx.tools, dynamic_name, args)
            assert stopped["ok"] is False
            assert len(calls) == 1

