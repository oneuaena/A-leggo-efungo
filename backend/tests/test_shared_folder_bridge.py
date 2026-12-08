"""Focused API coverage for the browser-owned shared-folder bridge."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlmodel import select

from app.db import session as open_session
from app.clock import now
from app.models_shared_bridge import BotSharedBridgeSession, BotSharedFileOperation
from app.services.shared_folder_bridge import (
    BRIDGE_RESULT_RETENTION_SECONDS,
    bridge_is_live,
    request_operation_for_bot,
)
from tests.harness import running_app


async def _create_case_and_bots(client, *names: str) -> tuple[str, list[str]]:
    case_response = await client.post("/api/cases", json={"title": "Shared bridge", "summary": ""})
    assert case_response.status_code == 200, case_response.text
    case_id = case_response.json()["id"]
    bot_slugs = []
    for name in names:
        created = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": name,
                "role": "共享文件桥接测试",
                "mandate": "仅在用户授权的共享目录中列出、读取或写入文件。",
                "tool_allowlist": [],
            },
        )
        assert created.status_code == 200, created.text
        bot_slugs.append(created.json()["slug"])
    return case_id, bot_slugs


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_bridge_is_scoped_to_case_bot_hashes_token_and_revokes_on_disconnect(tmp_path):
    async with running_app(tmp_path / "shared-bridge-scope.db") as client:
        case_id, (bot_a, bot_b) = await _create_case_and_bots(client, "Bridge Bot A", "Bridge Bot B")
        base_a = f"/api/cases/{case_id}/bots/{bot_a}/computer/shared"
        base_b = f"/api/cases/{case_id}/bots/{bot_b}/computer/shared"

        connected_a = await client.post(f"{base_a}/connect", json={})
        connected_b = await client.post(f"{base_b}/connect", json={})
        assert connected_a.status_code == connected_b.status_code == 200
        token_a = connected_a.json()["token"]
        token_b = connected_b.json()["token"]
        assert token_a != token_b
        assert connected_a.json()["write_enabled"] is False
        assert "root_handle" not in connected_a.json()
        assert "host_path" not in connected_a.json()

        with open_session() as db:
            row_a = db.get(BotSharedBridgeSession, connected_a.json()["session_id"])
            row_b = db.get(BotSharedBridgeSession, connected_b.json()["session_id"])
            assert row_a is not None and row_b is not None
            assert row_a.case_id == case_id and row_a.bot_slug == bot_a
            assert row_b.case_id == case_id and row_b.bot_slug == bot_b
            assert row_a.token_hash == hashlib.sha256(token_a.encode()).hexdigest()
            assert row_b.token_hash == hashlib.sha256(token_b.encode()).hexdigest()
            assert token_a not in repr(row_a) and token_b not in repr(row_b)
            assert bridge_is_live(db, case_id, bot_a) is True

        wrong_scope = await client.get(f"{base_b}/operations/next", headers=_auth(token_a))
        assert wrong_scope.status_code == 401

        queued_list = await client.post(
            f"{base_a}/operations", json={"operation": "list", "path": "claims"}
        )
        assert queued_list.status_code == 200, queued_list.text
        list_id = queued_list.json()["id"]
        listed = await client.get(f"{base_a}/operations/next", headers=_auth(token_a))
        assert listed.status_code == 200, listed.text
        assert listed.json()["operation"]["id"] == list_id
        assert listed.json()["operation"]["operation"] == "list"
        assert listed.json()["operation"]["path"] == "claims"
        list_completed = await client.post(
            f"{base_a}/operations/{list_id}/complete",
            headers=_auth(token_a),
            json={
                "ok": True,
                "result": {
                    "entries": [
                        {"name": "offer.txt", "kind": "file", "size_bytes": 32},
                        {"name": "exhibits", "kind": "directory"},
                    ]
                },
            },
        )
        assert list_completed.status_code == 200, list_completed.text
        assert list_completed.json()["result"]["entries"] == [
            {"name": "offer.txt", "kind": "file", "size_bytes": 32},
            {"name": "exhibits", "kind": "directory", "size_bytes": 0},
        ]

        queued = await client.post(
            f"{base_a}/operations", json={"operation": "read", "path": "claims/offer.txt"}
        )
        assert queued.status_code == 200, queued.text
        operation_id = queued.json()["id"]
        assert queued.json()["status"] == "pending"
        assert "content" not in queued.json()

        next_operation = await client.get(f"{base_a}/operations/next", headers=_auth(token_a))
        assert next_operation.status_code == 200, next_operation.text
        operation = next_operation.json()["operation"]
        assert operation["id"] == operation_id
        assert operation["operation"] == "read"
        assert operation["path"] == "claims/offer.txt"
        assert operation["status"] == "leased"
        assert "token" not in next_operation.text

        completed = await client.post(
            f"{base_a}/operations/{operation_id}/complete",
            headers=_auth(token_a),
            json={
                "ok": True,
                "result": {
                    "content_base64": base64.b64encode(b"The offer was signed on Monday.").decode("ascii"),
                    "size_bytes": len(b"The offer was signed on Monday."),
                },
            },
        )
        assert completed.status_code == 200, completed.text
        assert completed.json()["status"] == "completed"
        assert completed.json()["result"] == {
            "content_base64": base64.b64encode(b"The offer was signed on Monday.").decode("ascii"),
            "size_bytes": len(b"The offer was signed on Monday."),
        }

        heartbeat = await client.post(f"{base_a}/heartbeat", headers=_auth(token_a))
        assert heartbeat.status_code == 200
        assert heartbeat.json()["connected"] is True
        assert "token" not in heartbeat.json()

        # Connecting again rotates the token. The previous value cannot poll,
        # complete, heartbeat, or disconnect this case+Bot session.
        rotated = await client.post(f"{base_a}/connect", json={})
        assert rotated.status_code == 200
        token_a2 = rotated.json()["token"]
        assert token_a2 != token_a
        stale = await client.post(f"{base_a}/heartbeat", headers=_auth(token_a))
        assert stale.status_code == 401
        disconnected = await client.post(f"{base_a}/disconnect", headers=_auth(token_a2))
        assert disconnected.status_code == 200
        after_revoke = await client.get(f"{base_a}/operations/next", headers=_auth(token_a2))
        assert after_revoke.status_code == 401
        with open_session() as db:
            assert bridge_is_live(db, case_id, bot_a) is False


@pytest.mark.asyncio
async def test_bridge_write_is_explicit_and_paths_operations_and_results_are_bounded(tmp_path):
    async with running_app(tmp_path / "shared-bridge-write.db") as client:
        case_id, (bot_slug,) = await _create_case_and_bots(client, "Writable bridge bot")
        base = f"/api/cases/{case_id}/bots/{bot_slug}/computer/shared"
        read_only = await client.post(f"{base}/connect", json={})
        assert read_only.status_code == 200
        read_only_token = read_only.json()["token"]

        denied_write = await client.post(
            f"{base}/operations",
            json={
                "operation": "write",
                "path": "notes/draft.txt",
                "content_base64": base64.b64encode(b"not granted").decode("ascii"),
            },
        )
        assert denied_write.status_code == 403
        assert denied_write.json()["detail"]["code"] == "shared_write_not_granted"

        write_granted = await client.post(f"{base}/connect", json={"write_enabled": True})
        assert write_granted.status_code == 200
        token = write_granted.json()["token"]
        assert token != read_only_token
        assert write_granted.json()["write_enabled"] is True
        stale = await client.get(f"{base}/operations/next", headers=_auth(read_only_token))
        assert stale.status_code == 401

        queued = await client.post(
            f"{base}/operations",
            json={
                "operation": "write",
                "path": "notes/draft.txt",
                "content_base64": base64.b64encode(b"approved draft").decode("ascii"),
            },
        )
        assert queued.status_code == 200, queued.text
        operation_id = queued.json()["id"]
        next_operation = await client.get(f"{base}/operations/next", headers=_auth(token))
        assert next_operation.status_code == 200, next_operation.text
        assert next_operation.json()["operation"]["content_base64"] == base64.b64encode(b"approved draft").decode("ascii")

        completed = await client.post(
            f"{base}/operations/{operation_id}/complete",
            headers=_auth(token),
            json={"ok": True, "result": {"written_bytes": len(b"approved draft")}},
        )
        assert completed.status_code == 200, completed.text
        assert completed.json()["result"] == {"written_bytes": len(b"approved draft")}

        for bad_path in ("/etc/passwd", "../escape.txt", "notes/../../escape.txt", "C:/private.txt", "notes\\secret"):
            response = await client.post(
                f"{base}/operations", json={"operation": "read", "path": bad_path}
            )
            assert response.status_code == 422, (bad_path, response.text)

        invalid_kind = await client.post(
            f"{base}/operations", json={"operation": "exec", "path": "notes"}
        )
        assert invalid_kind.status_code == 422
        extra_host_path = await client.post(
            f"{base}/operations",
            json={"operation": "read", "path": "notes/file.txt", "host_path": "/etc/passwd"},
        )
        assert extra_host_path.status_code == 422
        extra_command = await client.post(
            f"{base}/operations",
            json={
                "operation": "write",
                "path": "notes/cmd.txt",
                "command": "id",
                "content_base64": base64.b64encode(b"x").decode("ascii"),
            },
        )
        assert extra_command.status_code == 422

        file_over_limit = base64.b64encode(b"x" * (10 * 1024 * 1024 + 1)).decode("ascii")
        oversized_write = await client.post(
            f"{base}/operations",
            json={"operation": "write", "path": "notes/large.txt", "content_base64": file_over_limit},
        )
        assert oversized_write.status_code == 413

        read_for_size_limit = await client.post(
            f"{base}/operations", json={"operation": "read", "path": "notes/large.txt"}
        )
        assert read_for_size_limit.status_code == 200
        oversized_read_id = read_for_size_limit.json()["id"]
        leased_read = await client.get(f"{base}/operations/next", headers=_auth(token))
        assert leased_read.status_code == 200
        assert leased_read.json()["operation"]["id"] == oversized_read_id
        oversized_read_result = await client.post(
            f"{base}/operations/{oversized_read_id}/complete",
            headers=_auth(token),
            json={
                "ok": True,
                "result": {"content_base64": file_over_limit, "size_bytes": 10 * 1024 * 1024 + 1},
            },
        )
        assert oversized_read_result.status_code == 413


@pytest.mark.asyncio
async def test_bot_operation_waits_for_browser_and_returns_bounded_binary_result(tmp_path):
    async with running_app(tmp_path / "shared-bridge-tool.db") as client:
        case_id, (bot_slug,) = await _create_case_and_bots(client, "Bridge tool bot")
        base = f"/api/cases/{case_id}/bots/{bot_slug}/computer/shared"
        connected = await client.post(f"{base}/connect", json={})
        assert connected.status_code == 200
        token = connected.json()["token"]
        raw_bytes = b"binary\x00file\xff"

        def request_from_bot():
            with open_session() as db:
                return request_operation_for_bot(
                    db,
                    case_id,
                    bot_slug,
                    "read",
                    "records/scan.bin",
                    timeout_seconds=5,
                )

        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(request_from_bot)
            operation = None
            for _ in range(100):
                response = await client.get(f"{base}/operations/next", headers=_auth(token))
                assert response.status_code == 200, response.text
                operation = response.json()["operation"]
                if operation is not None:
                    break
                await asyncio.sleep(0.025)
            assert operation is not None
            assert operation["operation"] == "read"
            assert operation["path"] == "records/scan.bin"

            completed = await client.post(
                f"{base}/operations/{operation['id']}/complete",
                headers=_auth(token),
                json={
                    "ok": True,
                    "result": {
                        "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
                        "size_bytes": len(raw_bytes),
                    },
                },
            )
            assert completed.status_code == 200, completed.text
            assert pending.result(timeout=2) == {
                "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
                "size_bytes": len(raw_bytes),
            }


@pytest.mark.asyncio
async def test_bridge_heartbeat_scrubs_abandoned_completed_file_result_after_retention(tmp_path):
    async with running_app(tmp_path / "shared-bridge-result-retention.db") as client:
        case_id, (bot_slug,) = await _create_case_and_bots(client, "Bridge result retention")
        base = f"/api/cases/{case_id}/bots/{bot_slug}/computer/shared"
        connected = await client.post(f"{base}/connect", json={})
        assert connected.status_code == 200, connected.text
        token = connected.json()["token"]
        queued = await client.post(f"{base}/operations", json={"operation": "read", "path": "scan.bin"})
        assert queued.status_code == 200, queued.text
        operation_id = queued.json()["id"]
        leased = await client.get(f"{base}/operations/next", headers=_auth(token))
        assert leased.status_code == 200 and leased.json()["operation"]["id"] == operation_id
        completed = await client.post(
            f"{base}/operations/{operation_id}/complete",
            headers=_auth(token),
            json={
                "ok": True,
                "result": {
                    "content_base64": base64.b64encode(b"abandoned binary result").decode("ascii"),
                    "size_bytes": len(b"abandoned binary result"),
                },
            },
        )
        assert completed.status_code == 200, completed.text

        with open_session() as db:
            row = db.exec(
                select(BotSharedFileOperation).where(BotSharedFileOperation.id == operation_id)
            ).first()
            assert row is not None and row.result_json is not None
            row.completed_at = (now() - timedelta(seconds=BRIDGE_RESULT_RETENTION_SECONDS + 1)).isoformat(
                timespec="microseconds"
            )
            db.add(row)
            db.commit()

        heartbeat = await client.post(f"{base}/heartbeat", headers=_auth(token))
        assert heartbeat.status_code == 200, heartbeat.text
        with open_session() as db:
            row = db.get(BotSharedFileOperation, operation_id)
            assert row is not None
            assert row.result_json is None
            assert row.content_base64 is None
