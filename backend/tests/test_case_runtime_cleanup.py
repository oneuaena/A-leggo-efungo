"""Case deletion also erases new runtime state and revokes detached grants."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlmodel import Session, select

from app.clock import now_iso
from app.db import get_engine
from app.models import Case, Evidence
from app.models_artifacts import ArtifactVersion
from app.models_computers import BotComputer, BotComputerJob
from app.models_connectors import (
    ConnectorApproval,
    ConnectorAssignment,
    ConnectorCredential,
    ConnectorInvocation,
    ConnectorOAuthState,
    ConnectorServer,
    ConnectorTool,
)
from app.models_pairing import DevicePairingChallenge, PairedDevice
from app.models_routine_runs import BotRoutineRun
from app.models_shared_bridge import BotSharedBridgeSession, BotSharedFileOperation
from app.services.shared_folder_bridge import bridge_is_live
from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def test_delete_case_cleans_runtime_records_and_detaches_mobile_grants(tmp_path, monkeypatch):
    async with running_app(tmp_path / "case-runtime-cleanup.db") as client:
        case_a = (await client.post("/api/cases", json={"title": "待删除案卷", "summary": ""})).json()["id"]
        case_b = (await client.post("/api/cases", json={"title": "保留案卷", "summary": ""})).json()["id"]
        destroyed: list[tuple[str, str]] = []
        from app.routers.bot_computers import _RUNTIME

        def fake_destroy(db, case_id: str, bot_slug: str):
            destroyed.append((case_id, bot_slug))
            row = _RUNTIME.get_row(db, case_id, bot_slug)
            assert row is not None
            row.status = "destroyed"
            row.tools_enabled = False
            db.add(row)
            db.commit()
            return row

        monkeypatch.setattr(_RUNTIME, "destroy", fake_destroy)
        stamp = now_iso()
        server_id = "connector-a"
        device_shared = PairedDevice(
            id="device-shared",
            label="Shared phone",
            case_ids=[case_a, case_b],
            scopes=["case:read"],
            token_hash="hash-a",
            refresh_token_hash="refresh-a",
            created_at=stamp,
        )
        device_only = PairedDevice(
            id="device-only",
            label="Single case phone",
            case_ids=[case_a],
            scopes=["case:read"],
            token_hash="hash-b",
            refresh_token_hash="refresh-b",
            created_at=stamp,
        )
        with Session(get_engine()) as db:
            db.add_all(
                [
                    BotComputer(
                        id="computer-a",
                        case_id=case_a,
                        bot_slug="research",
                        driver="bwrap",
                        status="running",
                        tools_enabled=True,
                    ),
                    BotComputerJob(
                        id="job-a",
                        case_id=case_a,
                        bot_slug="research",
                        status="completed",
                        argv_json='{"executable":"pwd"}',
                    ),
                    BotRoutineRun(
                        execution_id="run-a",
                        case_id=case_a,
                        routine_id="routine-a",
                        routine_kind="manual",
                        trigger_type="manual",
                        status="completed",
                        started_at=stamp,
                    ),
                    ArtifactVersion(
                        id="artifact-a",
                        case_id=case_a,
                        document_kind="plan",
                        version=1,
                        content="draft",
                        content_hash="hash",
                        source="user_edit",
                        author="owner",
                        created_at=stamp,
                    ),
                    ConnectorServer(
                        id=server_id,
                        case_id=case_a,
                        name="Local mock",
                        endpoint="http://127.0.0.1:43219/mcp",
                        oauth_enabled=True,
                    ),
                    ConnectorTool(
                        id="tool-a",
                        case_id=case_a,
                        server_id=server_id,
                        name="lookup",
                    ),
                    ConnectorAssignment(
                        id="assignment-a",
                        case_id=case_a,
                        bot_slug="research",
                        server_id=server_id,
                        tool_name="lookup",
                    ),
                    ConnectorApproval(
                        id="approval-a",
                        case_id=case_a,
                        bot_slug="research",
                        server_id=server_id,
                        tool_name="lookup",
                        arguments_ciphertext="encrypted",
                        expires_at=stamp,
                    ),
                    ConnectorCredential(
                        id="credential-a",
                        case_id=case_a,
                        server_id=server_id,
                        access_token_ciphertext="encrypted-access-token",
                    ),
                    ConnectorOAuthState(
                        state_hash="state-a",
                        case_id=case_a,
                        server_id=server_id,
                        verifier_ciphertext="encrypted-verifier",
                        redirect_uri="http://127.0.0.1/callback",
                        expires_at=stamp,
                    ),
                    ConnectorInvocation(
                        id="invocation-a",
                        case_id=case_a,
                        bot_slug="research",
                        server_id=server_id,
                        tool_name="lookup",
                        status="failed",
                    ),
                    DevicePairingChallenge(
                        id="challenge-a",
                        code_hash="hash-challenge-a",
                        case_ids=[case_a],
                        scopes=["case:read"],
                        expires_at=stamp,
                    ),
                    device_shared,
                    device_only,
                ]
            )
            db.commit()

        response = await client.delete(f"/api/cases/{case_a}")
        assert response.status_code == 200, response.text
        result = response.json()
        assert destroyed == [(case_a, "research")]
        assert result["bot_computers_destroyed"] == 1
        assert result["oauth_provider_revocation"] == [
            {"server_id": server_id, "status": "provider_revocation_unsupported", "error_code": ""}
        ]
        assert result["pairing_cleanup"] == {
            "devices_updated": 2,
            "devices_revoked": 1,
            "challenges_deleted": 1,
        }
        assert result["deleted_records"]["bot_computer_jobs"] == 1
        assert result["deleted_records"]["bot_routine_runs"] == 1
        assert result["deleted_records"]["artifact_versions"] == 1
        with Session(get_engine()) as db:
            assert db.get(Case, case_a) is None
            assert db.get(Case, case_b) is not None
            for model in (
                BotComputer,
                BotComputerJob,
                BotRoutineRun,
                ArtifactVersion,
                ConnectorServer,
                ConnectorTool,
                ConnectorAssignment,
                ConnectorApproval,
                ConnectorCredential,
                ConnectorOAuthState,
                ConnectorInvocation,
            ):
                assert db.exec(select(model).where(model.case_id == case_a)).all() == []
            assert db.get(DevicePairingChallenge, "challenge-a") is None
            shared = db.get(PairedDevice, "device-shared")
            assert shared.case_ids == [case_b]
            assert shared.revoked_at is None and shared.token_hash == "hash-a"
            revoked = db.get(PairedDevice, "device-only")
            assert revoked.case_ids == []
            assert revoked.revoked_at is not None
            assert revoked.token_hash is None and revoked.refresh_token_hash is None


async def test_case_delete_retains_database_and_uploads_if_runtime_destruction_fails(tmp_path, monkeypatch):
    async with running_app(tmp_path / "case-runtime-failure.db") as client:
        created = await client.post("/api/cases", json={"title": "运行时销毁失败", "summary": ""})
        case_id = created.json()["id"]
        upload = tmp_path / "private-evidence.txt"
        upload.write_text("case data", encoding="utf-8")
        with Session(get_engine()) as db:
            db.add(
                Evidence(
                    id="evidence-runtime-failure",
                    case_id=case_id,
                    filename="private-evidence.txt",
                    raw_text="case data",
                    storage_path=str(upload),
                )
            )
            db.add(
                BotComputer(
                    id="computer-runtime-failure",
                    case_id=case_id,
                    bot_slug="research",
                    driver="bwrap",
                    status="running",
                )
            )
            db.commit()

        from app.routers.bot_computers import _RUNTIME

        def fail_destroy(_db, _case_id: str, _bot_slug: str):
            raise RuntimeError("research: ComputerRuntimeError")

        monkeypatch.setattr(_RUNTIME, "destroy", fail_destroy)
        response = await client.delete(f"/api/cases/{case_id}")
        assert response.status_code == 409
        assert upload.read_text(encoding="utf-8") == "case data"
        with Session(get_engine()) as db:
            case = db.get(Case, case_id)
            assert case is not None and case.status == "deleting"
            assert db.get(BotComputer, "computer-runtime-failure") is not None
            assert db.get(Evidence, "evidence-runtime-failure") is not None


async def test_case_delete_preserves_oauth_credentials_and_files_until_provider_revokes(
    tmp_path, monkeypatch
):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("MCP_CONNECTOR_ENCRYPTION_KEY", key)
    monkeypatch.setenv("MCP_OAUTH_TEST_CLIENT_SECRET", "provider-secret-for-test")
    async with running_app(tmp_path / "case-oauth-revocation.db") as client:
        case_id = (await client.post("/api/cases", json={"title": "需撤销授权", "summary": ""})).json()["id"]
        import app.routers.cases as cases_router
        from app.services import connectors_runtime

        managed_backend = tmp_path / "managed-backend"
        monkeypatch.setattr(cases_router, "BACKEND_ROOT", managed_backend)
        upload_dir = managed_backend / "data" / "uploads" / case_id
        upload_dir.mkdir(parents=True)
        upload_path = upload_dir / "private.txt"
        upload_path.write_text("private source", encoding="utf-8")
        with Session(get_engine()) as db:
            db.add(
                Evidence(
                    id="evidence-provider-revocation",
                    case_id=case_id,
                    filename="private.txt",
                    raw_text="private source",
                    storage_path=str(upload_path),
                )
            )
            db.add(
                ConnectorServer(
                    id="provider-revoke-connector",
                    case_id=case_id,
                    name="OAuth provider",
                    endpoint="https://mcp.example.test/mcp",
                    oauth_enabled=True,
                    revocation_endpoint="https://oauth.example.test/revoke",
                    client_id="public-client-id",
                    client_secret_env="MCP_OAUTH_TEST_CLIENT_SECRET",
                )
            )
            db.add(
                ConnectorCredential(
                    id="provider-revoke-credential",
                    case_id=case_id,
                    server_id="provider-revoke-connector",
                    access_token_ciphertext=connectors_runtime._encrypt_text("access-token-value"),
                    refresh_token_ciphertext=connectors_runtime._encrypt_text("refresh-token-value"),
                )
            )
            db.commit()

        provider_calls: list[str] = []
        provider_payloads: list[dict] = []
        reject = {"value": True}

        class Response:
            def __init__(self, status_code: int) -> None:
                self.status_code = status_code

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class MockProviderClient:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def stream(self, method: str, url: str, *, data: dict, headers: dict | None = None):
                del headers
                assert method == "POST"
                provider_calls.append(url)
                provider_payloads.append(dict(data))
                return Response(503 if reject["value"] else 200)

        monkeypatch.setattr(connectors_runtime, "_client", lambda _timeout: MockProviderClient())

        failed = await client.delete(f"/api/cases/{case_id}")
        assert failed.status_code == 409
        assert failed.json()["detail"]["oauth_provider_revocation"] == [
            {
                "server_id": "provider-revoke-connector",
                "status": "provider_revocation_failed",
                "error_code": "oauth_revoke_failed",
            }
        ]
        assert provider_payloads[0]["token"] == "refresh-token-value"
        assert "grant_type" not in provider_payloads[0]
        assert upload_path.read_text(encoding="utf-8") == "private source"
        with Session(get_engine()) as db:
            assert db.get(Case, case_id) is not None
            credential = db.get(ConnectorCredential, "provider-revoke-credential")
            assert credential is not None and credential.revoked_at is None
            assert connectors_runtime._decrypt_text(credential.refresh_token_ciphertext or "") == "refresh-token-value"

        reject["value"] = False
        deleted = await client.delete(f"/api/cases/{case_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["oauth_provider_revocation"] == [
            {"server_id": "provider-revoke-connector", "status": "revoked", "error_code": ""}
        ]
        assert provider_calls == [
            "https://oauth.example.test/revoke",
            "https://oauth.example.test/revoke",
        ]
        assert not upload_path.exists()
        with Session(get_engine()) as db:
            assert db.get(Case, case_id) is None
            assert db.get(ConnectorCredential, "provider-revoke-credential") is None


async def test_case_delete_revokes_shared_bridge_and_cancels_pending_operations_for_retry(
    tmp_path, monkeypatch
):
    async with running_app(tmp_path / "case-shared-bridge-cleanup.db") as client:
        case_response = await client.post("/api/cases", json={"title": "共享目录删除", "summary": ""})
        assert case_response.status_code == 200
        case_id = case_response.json()["id"]
        bot_response = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "Shared folder bot",
                "role": "共享文件桥接测试",
                "mandate": "只在用户授权的共享目录里读取文件。",
                "tool_allowlist": [],
            },
        )
        assert bot_response.status_code == 200, bot_response.text
        bot_slug = bot_response.json()["slug"]
        base = f"/api/cases/{case_id}/bots/{bot_slug}/computer/shared"
        connected = await client.post(f"{base}/connect", json={"write_enabled": True})
        assert connected.status_code == 200, connected.text
        token = connected.json()["token"]

        leased_response = await client.post(
            f"{base}/operations",
            json={
                "operation": "write",
                "path": "drafts/claim.txt",
                "content_base64": "cHJpdmF0ZSB3cml0ZQ==",
            },
        )
        pending_response = await client.post(
            f"{base}/operations", json={"operation": "read", "path": "evidence/source.txt"}
        )
        assert leased_response.status_code == pending_response.status_code == 200
        leased_id = leased_response.json()["id"]
        pending_id = pending_response.json()["id"]
        poll = await client.get(f"{base}/operations/next", headers={"Authorization": f"Bearer {token}"})
        assert poll.status_code == 200 and poll.json()["operation"]["id"] == leased_id
        completed_write = await client.post(
            f"{base}/operations/{leased_id}/complete",
            headers={"Authorization": f"Bearer {token}"},
            json={"ok": True, "result": {"written_bytes": len(b"private write")}},
        )
        assert completed_write.status_code == 200, completed_write.text
        poll = await client.get(f"{base}/operations/next", headers={"Authorization": f"Bearer {token}"})
        assert poll.status_code == 200 and poll.json()["operation"]["id"] == pending_id
        completed_read = await client.post(
            f"{base}/operations/{pending_id}/complete",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "ok": True,
                "result": {
                    "content_base64": "cHJpdmF0ZSByZWFk",
                    "size_bytes": len(b"private read"),
                },
            },
        )
        assert completed_read.status_code == 200, completed_read.text
        queued_response = await client.post(
            f"{base}/operations", json={"operation": "read", "path": "evidence/pending.txt"}
        )
        assert queued_response.status_code == 200, queued_response.text
        queued_id = queued_response.json()["id"]

        with Session(get_engine()) as db:
            db.add(
                BotComputer(
                    id="computer-for-bridge-cleanup",
                    case_id=case_id,
                    bot_slug=bot_slug,
                    driver="bwrap",
                    status="running",
                )
            )
            db.commit()

        from app.routers.bot_computers import _RUNTIME

        def fail_destroy(_db, _case_id: str, _bot_slug: str):
            raise RuntimeError("sandbox cleanup is temporarily unavailable")

        monkeypatch.setattr(_RUNTIME, "destroy", fail_destroy)
        failed = await client.delete(f"/api/cases/{case_id}")
        assert failed.status_code == 409

        with Session(get_engine()) as db:
            case = db.get(Case, case_id)
            bridge = db.get(BotSharedBridgeSession, connected.json()["session_id"])
            leased = db.get(BotSharedFileOperation, leased_id)
            completed = db.get(BotSharedFileOperation, pending_id)
            pending = db.get(BotSharedFileOperation, queued_id)
            assert case is not None and case.status == "deleting"
            assert bridge is not None
            assert bridge.token_hash is None
            assert bridge.write_enabled is False
            assert bridge.disconnected_at is not None
            assert bridge.lease_expires_at == bridge.disconnected_at
            assert bridge_is_live(db, case_id, bot_slug) is False
            assert leased is not None and leased.status == "completed"
            assert completed is not None and completed.status == "completed"
            assert leased.result_json is None and completed.result_json is None
            for operation in (leased, completed, pending):
                assert operation is not None
                assert operation.status in {"completed", "cancelled"}
                if operation.status == "cancelled":
                    assert operation.error == "case_deleted"
                    assert operation.completed_at is not None
                    assert operation.lease_expires_at is None
                assert operation.content_base64 is None
                assert operation.result_json is None

        def allow_destroy(db, current_case_id: str, current_bot_slug: str):
            row = _RUNTIME.get_row(db, current_case_id, current_bot_slug)
            assert row is not None
            row.status = "destroyed"
            row.tools_enabled = False
            db.add(row)
            db.commit()
            return row

        monkeypatch.setattr(_RUNTIME, "destroy", allow_destroy)
        deleted = await client.delete(f"/api/cases/{case_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["shared_folder_bridge_cleanup"] == {
            "bridge_sessions_invalidated": 1,
            # Cancellation and token invalidation happen on the first delete
            # attempt, before runtime destruction; this retry only completes it.
            "operations_cancelled": 0,
        }
        assert deleted.json()["deleted_records"]["shared_file_operations"] == 3
        assert deleted.json()["deleted_records"]["shared_bridge_sessions"] == 1
        with Session(get_engine()) as db:
            assert db.get(Case, case_id) is None
            assert db.get(BotSharedBridgeSession, connected.json()["session_id"]) is None
            assert db.get(BotSharedFileOperation, leased_id) is None
            assert db.get(BotSharedFileOperation, pending_id) is None
            assert db.get(BotSharedFileOperation, queued_id) is None
