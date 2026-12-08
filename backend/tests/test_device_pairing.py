"""End-to-end tests for local-owner mobile pairing and revocable sessions."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException
from sqlmodel import SQLModel, select

from app.db import get_engine, reset_engine, session as open_session
from app.models import AuditLog, Case
from app.models_pairing import DevicePairingChallenge, PairedDevice
from app.services.device_pairing import required_device_scope, verify_device_token


@pytest.fixture
def pairing_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'pairing.db'}")
    monkeypatch.setenv("DEVICE_PAIRING_SECRET", "test-only-secret-with-at-least-32-bytes-long")
    monkeypatch.setenv("REMOTE_CONTROL_PUBLIC_BASE_URL", "https://app.example.test")
    monkeypatch.setenv("REMOTE_CONTROL_API_BASE_URL", "https://api.example.test:8443")
    reset_engine()
    # Importing both modules registers the app tables with SQLModel metadata.
    from app import models as _models  # noqa: F401
    from app import models_pairing as _pairing_models  # noqa: F401

    SQLModel.metadata.create_all(get_engine())
    with open_session() as db:
        db.add(Case(id="case-a", title="A 案卷", status="active", lifecycle_stage="intake"))
        db.add(Case(id="case-b", title="B 案卷", status="active", lifecycle_stage="intake"))
        db.commit()

    from app.routers.device_pairing import router

    app = FastAPI()
    app.include_router(router)

    @app.get("/__protected/{case_id}")
    def protected_case(case_id: str, authorization: str | None = Header(default=None)):
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status_code=401, detail="unauthorized")
        with open_session() as db:
            claims = verify_device_token(db, token, case_id=case_id, required_scope="case:read")
        if claims is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return {"case_id": case_id, "device_id": claims["device_id"]}

    yield app
    reset_engine()


async def _client(app, *, address=("127.0.0.1", 54321)):
    transport = httpx.ASGITransport(app=app, client=address)
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1")


@pytest.mark.asyncio
async def test_pair_auth_heartbeat_and_revoke_chain(pairing_app):
    async with await _client(pairing_app) as client:
        challenge_response = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read", "messages:read"]},
        )
        assert challenge_response.status_code == 200
        challenge = challenge_response.json()
        assert len(challenge["pairing_code"]) >= 40
        assert challenge["expires_in_seconds"] <= 300
        assert challenge["qr_data_url"].startswith("data:image/svg+xml;base64,")
        qr_svg = base64.b64decode(challenge["qr_data_url"].split(",", 1)[1]).decode()
        assert "<svg" in qr_svg and "<path" in qr_svg
        assert "#pair=" in challenge["qr_payload"]
        # Pairing material is in a client fragment, never a request query.
        assert "?" not in challenge["qr_payload"]
        fragment = challenge["qr_payload"].split("#pair=", 1)[1]
        fragment += "=" * (-len(fragment) % 4)
        qr_claim = json.loads(base64.urlsafe_b64decode(fragment))
        assert qr_claim["challenge_id"] == challenge["challenge_id"]
        assert qr_claim["pairing_code"] == challenge["pairing_code"]
        assert qr_claim["api_base_url"] == "https://api.example.test:8443"

        status = await client.get(f"/api/pairing/challenges/{challenge['challenge_id']}")
        assert status.status_code == 200 and status.json()["status"] == "pending"

        paired_response = await client.post(
            "/api/pairing/exchange",
            json={
                "challenge_id": challenge["challenge_id"],
                "pairing_code": challenge["pairing_code"],
                "label": "Owner phone",
            },
        )
        assert paired_response.status_code == 200
        paired = paired_response.json()
        token = paired["access_token"]
        refresh_token = paired["refresh_token"]
        assert paired["device"]["case_ids"] == ["case-a"]
        assert paired["access_expires_in_seconds"] <= 15 * 60
        assert paired["refresh_expires_in_seconds"] > paired["access_expires_in_seconds"]

        with open_session() as db:
            device = db.get(PairedDevice, paired["device"]["id"])
            challenge_row = db.get(DevicePairingChallenge, challenge["challenge_id"])
            assert device is not None and device.token_hash != token
            assert device.refresh_token_hash != refresh_token
            assert challenge_row.code_hash != challenge["pairing_code"]
            assert challenge_row.consumed_at is not None
            audit_rows = db.exec(select(AuditLog)).all()
            audit_text = " ".join(row.payload_json for row in audit_rows)
            assert challenge["pairing_code"] not in audit_text
            assert token not in audit_text and refresh_token not in audit_text
            assert verify_device_token(db, token) is None
            assert verify_device_token(db, token, required_scope="messages:read") is None
            assert verify_device_token(
                db, token, case_id="case-a", required_scope="messages:read"
            ) is not None

        authorized = await client.get(
            "/__protected/case-a", headers={"Authorization": f"Bearer {token}"}
        )
        assert authorized.status_code == 200
        denied_cross_case = await client.get(
            "/__protected/case-b", headers={"Authorization": f"Bearer {token}"}
        )
        assert denied_cross_case.status_code == 401

        from datetime import timedelta

        from app.clock import now

        with open_session() as db:
            device = db.get(PairedDevice, paired["device"]["id"])
            device.last_seen_at = (now() - timedelta(seconds=91)).isoformat(timespec="microseconds")
            db.add(device)
            db.commit()
        devices = await client.get("/api/pairing/devices")
        assert devices.status_code == 200
        offline = devices.json()["devices"][0]
        assert offline["status"] == "offline" and offline["online"] is False

        heartbeat = await client.post(
            "/api/pairing/heartbeat", headers={"Authorization": f"Bearer {token}"}
        )
        assert heartbeat.status_code == 200 and heartbeat.json()["online"] is True
        devices = await client.get("/api/pairing/devices")
        listed = devices.json()["devices"][0]
        assert listed["id"] == paired["device"]["id"]
        assert listed["status"] == "online" and listed["online"] is True

        challenge_status = await client.get(f"/api/pairing/challenges/{challenge['challenge_id']}")
        assert challenge_status.json()["status"] == "claimed"
        replay = await client.post(
            "/api/pairing/exchange",
            json={
                "challenge_id": challenge["challenge_id"],
                "pairing_code": challenge["pairing_code"],
                "label": "Replay phone",
            },
        )
        assert replay.status_code == 400

        revoked = await client.post(f"/api/pairing/devices/{paired['device']['id']}/revoke")
        assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
        old_token_denied = await client.get(
            "/__protected/case-a", headers={"Authorization": f"Bearer {token}"}
        )
        assert old_token_denied.status_code == 401
        heartbeat_denied = await client.post(
            "/api/pairing/heartbeat", headers={"Authorization": f"Bearer {token}"}
        )
        refresh_denied = await client.post("/api/pairing/refresh", json={"refresh_token": refresh_token})
        assert heartbeat_denied.status_code == 401
        assert refresh_denied.status_code == 401


@pytest.mark.asyncio
async def test_refresh_rotates_access_and_refresh_credentials(pairing_app):
    async with await _client(pairing_app) as client:
        challenge = (
            await client.post(
                "/api/pairing/challenges",
                json={"case_ids": ["case-a"], "scopes": ["case:read"]},
            )
        ).json()
        paired = (
            await client.post(
                "/api/pairing/exchange",
                json={
                    "challenge_id": challenge["challenge_id"],
                    "pairing_code": challenge["pairing_code"],
                    "label": "Tablet",
                },
            )
        ).json()
        refreshed = await client.post(
            "/api/pairing/refresh", json={"refresh_token": paired["refresh_token"]}
        )
        assert refreshed.status_code == 200
        rotated = refreshed.json()
        assert rotated["access_token"] != paired["access_token"]
        assert rotated["refresh_token"] != paired["refresh_token"]
        old_refresh = await client.post(
            "/api/pairing/refresh", json={"refresh_token": paired["refresh_token"]}
        )
        assert old_refresh.status_code == 401
        old_access = await client.get(
            "/__protected/case-a", headers={"Authorization": f"Bearer {paired['access_token']}"}
        )
        new_access = await client.get(
            "/__protected/case-a", headers={"Authorization": f"Bearer {rotated['access_token']}"}
        )
        assert old_access.status_code == 401
        assert new_access.status_code == 200


@pytest.mark.asyncio
async def test_expired_challenge_replay_case_binding_and_loopback_owner(pairing_app):
    async with await _client(pairing_app) as client:
        challenge = (
            await client.post(
                "/api/pairing/challenges",
                json={"case_ids": ["case-a"], "scopes": ["case:read"]},
            )
        ).json()
        from datetime import timedelta

        from app.clock import now

        with open_session() as db:
            row = db.get(DevicePairingChallenge, challenge["challenge_id"])
            row.expires_at = (now() - timedelta(seconds=1)).isoformat(timespec="microseconds")
            db.add(row)
            db.commit()
        expired = await client.post(
            "/api/pairing/exchange",
            json={
                "challenge_id": challenge["challenge_id"],
                "pairing_code": challenge["pairing_code"],
                "label": "Old phone",
            },
        )
        assert expired.status_code == 400
        state = await client.get(f"/api/pairing/challenges/{challenge['challenge_id']}")
        assert state.json()["status"] == "expired"

    async with await _client(pairing_app, address=("192.168.1.50", 54321)) as remote:
        denied = await remote.post("/api/pairing/challenges", json={"case_ids": ["case-a"]})
        assert denied.status_code == 403
        cleartext_exchange = await remote.post(
            "/api/pairing/exchange",
            json={"challenge_id": "challenge", "pairing_code": "code", "label": "Phone"},
        )
        assert cleartext_exchange.status_code == 403
    # Reverse proxies can make a remote peer look like loopback. Public Host
    # values still cannot reach owner-only challenge creation.
    async with await _client(pairing_app) as proxied_remote:
        denied_host = await proxied_remote.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"]},
            headers={"Host": "app.example.test", "X-Forwarded-Host": "app.example.test"},
        )
        assert denied_host.status_code == 403


@pytest.mark.asyncio
async def test_missing_persistent_secret_fails_closed_and_scope_map_denies_unknown_routes(
    pairing_app, monkeypatch
):
    monkeypatch.delenv("DEVICE_PAIRING_SECRET")
    async with await _client(pairing_app) as client:
        denied = await client.post("/api/pairing/challenges", json={"case_ids": ["case-a"]})
        assert denied.status_code == 503
    assert required_device_scope("GET", "/api/cases/case-a") == "case:read"
    assert required_device_scope("GET", "/api/cases/case-a/stream") == "case:read"
    assert required_device_scope("GET", "/api/cases/case-a/messages") == "messages:read"
    assert required_device_scope("GET", "/api/cases/case-a/bot-routine-runs") == "routines:read"
    assert required_device_scope("POST", "/api/cases/case-a/actions/act-1/submit") == "approvals:write"
    assert required_device_scope("GET", "/api/cases/case-a/connectors") == "approvals:read"
    assert required_device_scope(
        "POST", "/api/cases/case-a/connectors/conn-1/tools/search/approve"
    ) == "approvals:write"
    assert required_device_scope(
        "POST", "/api/cases/case-a/connectors/conn-1/tools/search/call"
    ) is None
    assert required_device_scope("GET", "/api/cases/case-a/artifacts/claim/versions") == "files:read"
    assert required_device_scope("POST", "/api/cases/case-a/artifacts/claim/versions") == "files:write"
    assert required_device_scope("OPTIONS", "/api/cases/case-a") is None


@pytest.mark.asyncio
async def test_non_tls_remote_pairing_base_is_rejected(pairing_app, monkeypatch):
    monkeypatch.setenv("REMOTE_CONTROL_API_BASE_URL", "http://192.168.1.2:8000")
    async with await _client(pairing_app) as client:
        response = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
        )
    assert response.status_code == 503
    assert "HTTPS" in response.json()["detail"]


@pytest.mark.asyncio
async def test_pairing_base_urls_must_be_origins_without_paths(pairing_app, monkeypatch):
    monkeypatch.setenv("REMOTE_CONTROL_PUBLIC_BASE_URL", "https://app.example.test/nested")
    async with await _client(pairing_app) as client:
        response = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
        )
    assert response.status_code == 503
    assert "origin-only" in response.json()["detail"]


@pytest.mark.asyncio
async def test_configured_remote_pairing_requires_case_binding(pairing_app):
    async with await _client(pairing_app) as client:
        no_case = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": [], "scopes": ["case:read"]},
        )
        heartbeat_only = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["device:heartbeat"]},
        )
    assert no_case.status_code == 422
    assert heartbeat_only.status_code == 422
    assert required_device_scope("GET", "/api/cases/case-a/unknown-private-route") is None
    assert required_device_scope("GET", "/api/cases") is None

