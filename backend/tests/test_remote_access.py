"""Integration coverage for the remote paired-device boundary."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.db import init_db, reset_engine, session as open_session
from app.models import Case
from app.services.device_pairing import create_pairing_challenge, exchange_pairing_code, revoke_paired_device


@pytest.fixture
def remote_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'remote.db'}")
    monkeypatch.setenv("DEVICE_PAIRING_SECRET", "test-only-secret-with-at-least-32-bytes-long")
    monkeypatch.setenv("REMOTE_CONTROL_ENABLED", "true")
    monkeypatch.setenv("REMOTE_CONTROL_PUBLIC_BASE_URL", "https://app.example.test")
    monkeypatch.setenv("REMOTE_CONTROL_API_BASE_URL", "https://api.example.test:8443")
    monkeypatch.setenv("REMOTE_CONTROL_TRUSTED_PROXY_IPS", "203.0.113.40")
    reset_engine()

    from app.main import create_app

    app = create_app()
    init_db()
    with open_session() as db:
        db.add(Case(id="case-a", title="A 案卷", status="active", lifecycle_stage="intake"))
        db.add(Case(id="case-b", title="B 案卷", status="active", lifecycle_stage="intake"))
        db.commit()
        challenge = create_pairing_challenge(
            db, case_ids=["case-a"], scopes=["case:read", "routines:read"]
        )
        paired = exchange_pairing_code(
            db,
            challenge_id=challenge.challenge_id,
            pairing_code=challenge.pairing_code,
            label="Integration phone",
        )
        credentials = {
            "device_id": paired.device_id,
            "access_token": paired.access_token,
            "refresh_token": paired.refresh_token,
        }

    yield app, credentials
    reset_engine()


def _async_client(app, *, address: tuple[str, int], base_url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=address), base_url=base_url)


@pytest.mark.asyncio
async def test_remote_access_checks_tls_host_origin_exact_case_and_scope(remote_app):
    app, credentials = remote_app
    token = credentials["access_token"]
    headers = {"Authorization": f"Bearer {token}", "Origin": "https://app.example.test"}

    async with _async_client(app, address=("203.0.113.51", 54000), base_url="https://api.example.test:8443") as client:
        allowed = await client.get("/api/cases/case-a", headers=headers)
        assert allowed.status_code == 200
        assert allowed.json()["id"] == "case-a"
        routine_history = await client.get("/api/cases/case-a/bot-routine-runs", headers=headers)
        assert routine_history.status_code == 200
        assert routine_history.json()["runs"] == []

        # The JWT is tied to one exact case and one exact operation scope.
        other_case = await client.get("/api/cases/case-b", headers=headers)
        assert other_case.status_code == 401
        wrong_scope = await client.patch(
            "/api/cases/case-a/region", json={"region_code": "ON"}, headers=headers
        )
        assert wrong_scope.status_code == 401
        missing_bearer = await client.get(
            "/api/cases/case-a", headers={"Origin": "https://app.example.test"}
        )
        assert missing_bearer.status_code == 401
        unknown_route = await client.get(
            "/api/cases/case-a/private-export", headers=headers
        )
        assert unknown_route.status_code == 403

    async with _async_client(app, address=("203.0.113.51", 54000), base_url="https://evil.example.test") as wrong_host:
        denied = await wrong_host.get(
            "/api/cases/case-a", headers={**headers, "Host": "evil.example.test"}
        )
        assert denied.status_code == 403

    async with _async_client(app, address=("203.0.113.51", 54000), base_url="https://api.example.test:8443") as wrong_origin:
        denied = await wrong_origin.get(
            "/api/cases/case-a",
            headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.example.test"},
        )
        assert denied.status_code == 403

    async with _async_client(app, address=("203.0.113.51", 54000), base_url="http://api.example.test:8443") as cleartext:
        denied = await cleartext.get("/api/cases/case-a", headers=headers)
        assert denied.status_code == 403


@pytest.mark.asyncio
async def test_untrusted_forwarded_headers_cannot_forge_public_host(remote_app):
    app, credentials = remote_app
    async with _async_client(app, address=("203.0.113.51", 54000), base_url="https://evil.example.test") as client:
        response = await client.get(
            "/api/cases/case-a",
            headers={
                "Authorization": f"Bearer {credentials['access_token']}",
                "Origin": "https://app.example.test",
                "X-Forwarded-Host": "api.example.test:8443",
                "X-Forwarded-Proto": "https",
            },
        )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_configured_proxy_can_supply_public_https_authority(remote_app):
    app, credentials = remote_app
    async with _async_client(app, address=("203.0.113.40", 54000), base_url="http://backend.internal:8000") as client:
        response = await client.get(
            "/api/cases/case-a",
            headers={
                "Authorization": f"Bearer {credentials['access_token']}",
                "Origin": "https://app.example.test",
                "X-Forwarded-Host": "api.example.test:8443",
                "X-Forwarded-Proto": "https",
            },
        )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_local_owner_can_create_pairing_for_public_mobile_route(remote_app):
    app, _credentials = remote_app
    async with _async_client(app, address=("127.0.0.1", 54321), base_url="http://127.0.0.1:8000") as client:
        response = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read", "messages:read"]},
            headers={"Origin": "http://127.0.0.1:3000"},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["qr_payload"].startswith("https://app.example.test/#pair=")
    claim = payload["qr_payload"].split("#pair=", 1)[1]
    import base64
    import json

    claim += "=" * (-len(claim) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(claim))
    assert decoded["api_base_url"] == "https://api.example.test:8443"


@pytest.mark.asyncio
async def test_public_proxy_cannot_create_owner_pairing_challenge(remote_app):
    app, _credentials = remote_app
    async with _async_client(app, address=("203.0.113.40", 54000), base_url="http://backend.internal:8000") as client:
        response = await client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
            headers={
                "Origin": "https://app.example.test",
                "X-Forwarded-Host": "api.example.test:8443",
                "X-Forwarded-Proto": "https",
            },
        )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_oauth_redirect_accepts_provider_referer_but_still_requires_state(remote_app):
    app, _ = remote_app
    async with _async_client(app, address=("203.0.113.51", 54000), base_url="https://api.example.test:8443") as client:
        response = await client.get(
            "/api/connectors/oauth/callback?state=invalid-state&error=access_denied",
            headers={"Referer": "https://identity-provider.example/authorize"},
        )
    # The middleware lets the provider redirect reach the OAuth state checker;
    # the invalid one-time state is still rejected by the callback handler.
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "oauth_state_invalid"


@pytest.mark.asyncio
async def test_active_case_stream_closes_after_device_revocation(remote_app, monkeypatch):
    app, credentials = remote_app
    from app.routers import stream

    monkeypatch.setattr(stream, "sse_heartbeat_seconds", lambda: 0.02)
    async with _async_client(app, address=("203.0.113.51", 54000), base_url="https://api.example.test:8443") as client:
        stream_task = asyncio.create_task(
            client.get(
                "/api/cases/case-a/stream",
                headers={
                    "Authorization": f"Bearer {credentials['access_token']}",
                    "Origin": "https://app.example.test",
                },
            )
        )
        await asyncio.sleep(0.04)
        with open_session() as db:
            revoke_paired_device(db, credentials["device_id"])
        response = await asyncio.wait_for(stream_task, timeout=1)

    assert response.status_code == 200
    assert b"event_type\": \"device_revoked\"" in response.content
    # A token revoked while connected cannot continue to receive later events.
    assert b"device_revoked" in response.content
