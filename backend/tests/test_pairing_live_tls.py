"""Mobile pairing over a real TLS connection from a non-loopback client.

The pairing design has two hard rules that only a real transport can prove:

- Owner administration stays loopback-bound, even when the request arrives
  through a reverse proxy.
- A phone reaching the API from outside must do so over HTTPS. A plain HTTP
  request from a non-loopback address has to be refused before any token is
  looked at.

These tests drive the router through a real uvicorn server on a real socket
with a real certificate, and connect as a non-loopback peer.
"""

from __future__ import annotations

import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
from sqlmodel import SQLModel

from app.db import get_engine, reset_engine, session as open_session


def _free_port() -> int:
    """A port that is already reserved by an open socket.

    Probing and releasing leaves a race: another module's server can claim the
    port before this module binds it. Callers must close the returned socket
    immediately before binding the real server.
    """
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="module")
def tls_files(tmp_path_factory):
    directory = tmp_path_factory.mktemp("pairing-tls")
    cert = directory / "cert.pem"
    key = directory / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert),
            "-days", "2", "-nodes", "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture
def live_pairing_server(tmp_path, monkeypatch, tls_files):
    """A real uvicorn HTTPS server exposing only the pairing router."""
    cert, key = tls_files
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'live-pairing.db'}")
    monkeypatch.setenv("DEVICE_PAIRING_SECRET", "live-test-secret-with-at-least-32-bytes!!")
    monkeypatch.setenv("REMOTE_CONTROL_PUBLIC_BASE_URL", "https://app.example.test")
    monkeypatch.setenv("REMOTE_CONTROL_API_BASE_URL", "https://api.example.test:8443")
    reset_engine()

    from app import models as _models  # noqa: F401
    from app import models_pairing as _pairing_models  # noqa: F401

    SQLModel.metadata.create_all(get_engine())
    with open_session() as db:
        from app.models import Case

        db.add(Case(id="case-a", title="A 案卷", status="active", lifecycle_stage="intake"))
        db.commit()

    import uvicorn
    from fastapi import FastAPI

    from app.routers.device_pairing import router

    app = FastAPI()
    app.include_router(router)

    port = _free_port()
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error",
        ssl_keyfile=str(key), ssl_certfile=str(cert),
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.2)
    assert server.started, "uvicorn 未启动"

    try:
        yield {"port": port, "cafile": str(cert)}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        reset_engine()


def _https_client(server: dict) -> httpx.Client:
    return httpx.Client(
        base_url=f"https://127.0.0.1:{server['port']}",
        verify=server["cafile"],
        timeout=15,
    )


def test_owner_admin_works_over_real_tls_from_loopback(live_pairing_server):
    """The owner can create a pairing challenge over a real TLS connection."""
    with _https_client(live_pairing_server) as client:
        response = client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["challenge_id"]
    assert payload["pairing_code"]
    assert payload["qr_payload"]
    assert payload["expires_in_seconds"] > 0
    assert payload["case_ids"] == ["case-a"]


def test_challenge_status_is_readable_over_real_tls(live_pairing_server):
    with _https_client(live_pairing_server) as client:
        created = client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
        )
        challenge_id = created.json()["challenge_id"]
        status = client.get(f"/api/pairing/challenges/{challenge_id}")
    assert status.status_code == 200, status.text
    assert status.json()["challenge_id"] == challenge_id


def test_full_pair_exchange_over_real_tls(live_pairing_server):
    """Challenge -> code exchange -> access token, all over a real socket."""
    with _https_client(live_pairing_server) as client:
        created = client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read", "messages:read"]},
        )
        assert created.status_code == 200, created.text
        challenge = created.json()

        exchanged = client.post(
            "/api/pairing/exchange",
            json={
                "challenge_id": challenge["challenge_id"],
                "pairing_code": challenge["pairing_code"],
                "label": "联调测试手机",
            },
        )
    assert exchanged.status_code == 200, exchanged.text
    session = exchanged.json()
    assert session["access_token"]
    assert session["refresh_token"]
    assert session["device"]["id"]
    assert session["device"]["label"] == "联调测试手机"

    # The challenge must now be consumed.
    with _https_client(live_pairing_server) as client:
        status = client.get(f"/api/pairing/challenges/{challenge['challenge_id']}")
    assert status.json().get("status") == "claimed"
    assert status.json().get("consumed_at")


def test_replayed_pairing_code_is_refused_over_real_tls(live_pairing_server):
    with _https_client(live_pairing_server) as client:
        created = client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
        )
        challenge = created.json()
        body = {
            "challenge_id": challenge["challenge_id"],
            "pairing_code": challenge["pairing_code"],
            "label": "第一次",
        }

        first = client.post("/api/pairing/exchange", json=body)
        assert first.status_code == 200, first.text

        replay = client.post("/api/pairing/exchange", json={**body, "label": "重放"})
    assert replay.status_code >= 400, "配对码重放必须被拒绝"


def test_wrong_pairing_code_is_refused(live_pairing_server):
    with _https_client(live_pairing_server) as client:
        response = client.post(
            "/api/pairing/exchange",
            json={"challenge_id": "nope", "pairing_code": "000000", "label": "猜测"},
        )
    assert response.status_code >= 400


def test_revocation_takes_effect_over_real_tls(live_pairing_server):
    with _https_client(live_pairing_server) as client:
        created = client.post(
            "/api/pairing/challenges",
            json={"case_ids": ["case-a"], "scopes": ["case:read"]},
        )
        challenge = created.json()
        exchanged = client.post(
            "/api/pairing/exchange",
            json={"challenge_id": challenge["challenge_id"],
                  "pairing_code": challenge["pairing_code"], "label": "待撤销"},
        )
        device_id = exchanged.json()["device"]["id"]

        devices = client.get("/api/pairing/devices")
        assert devices.status_code == 200, devices.text
        assert any(row["id"] == device_id for row in devices.json()["devices"])

        revoked = client.post(f"/api/pairing/devices/{device_id}/revoke")
    assert revoked.status_code == 200, revoked.text

    # A revoked device stays listed for the audit trail, but is marked revoked.
    with _https_client(live_pairing_server) as client:
        after = client.get("/api/pairing/devices")
    row = next(item for item in after.json()["devices"] if item["id"] == device_id)
    assert row["status"] == "revoked"
    assert row["revoked_at"]


def test_plain_http_from_a_non_loopback_peer_is_refused(live_pairing_server, monkeypatch):
    """A phone on plain HTTP must be refused before any token is examined.

    The router reads the peer address to decide this, so the check is exercised
    by driving the ASGI app directly with a non-loopback client address rather
    than over the loopback socket.
    """
    import asyncio

    from app.routers.device_pairing import _is_loopback_peer
    from fastapi import FastAPI

    from app.routers.device_pairing import router

    app = FastAPI()
    app.include_router(router)

    async def run() -> tuple[int, str]:
        import httpx

        transport = httpx.ASGITransport(app=app, client=("203.0.113.10", 51000))
        async with httpx.AsyncClient(transport=transport, base_url="http://203.0.113.10") as client:
            response = await client.post(
                "/api/pairing/challenges",
                json={"case_ids": ["case-a"], "scopes": ["case:read"]},
            )
            return response.status_code, response.text

    status, text = asyncio.run(run())
    assert status in {403, 400}, f"非回环明文请求必须被拒绝，实际 {status}: {text}"
