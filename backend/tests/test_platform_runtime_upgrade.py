"""Exercise the new connector and boundary code using real local protocols."""

import asyncio
import importlib.util
import json
import socket
import threading
from contextlib import contextmanager

import uvicorn
from cryptography.fernet import Fernet
from sqlmodel import select

from app.db import session
from app.message_bus import notify_user
from app.models_notifications import NotificationDelivery, NotificationTarget
from app.services import notifications
from app.services.bot_computer_runtime import DESKTOP_BUILD_CONTEXT
from examples.mcp_calendar import app as calendar_app
from tests.harness import running_app


def test_public_proxy_refuses_private_and_mixed_resolution(monkeypatch):
    spec = importlib.util.spec_from_file_location("desktop_egress", DESKTOP_BUILD_CONTEXT / "egress_proxy.py")
    proxy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proxy)
    assert all(not proxy.is_public(addr) for addr in (
        "127.0.0.1", "10.0.0.2", "172.16.0.10", "192.168.10.1", "169.254.169.254",
        "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "224.0.0.1",
    ))
    assert proxy.is_public("1.1.1.1")

    def resolve(host, port, *args):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port))
                for address in ("1.1.1.1", "127.0.0.1")]

    import pytest

    monkeypatch.setattr(proxy.socket, "getaddrinfo", resolve)
    with pytest.raises(proxy.BlockedAddress):
        proxy.connect_public("mixed.example", 443)


@contextmanager
def local_mcp_server(app):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
        thread.start()
        import time

        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        assert server.started
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


async def test_calendar_mcp_uses_real_protocol_and_write_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_CONNECTOR_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with local_mcp_server(calendar_app) as endpoint:
        async with running_app(tmp_path / "calendar-mcp.db", fake_llm=False) as client:
            case = await client.post("/api/cases", json={"title": "日程 MCP 验收"})
            base = f"/api/cases/{case.json()['id']}/connectors"
            registration = await client.post(base, json={"name": "Calendar MCP", "endpoint": endpoint})
            assert registration.status_code == 200, registration.text
            connector = f"{base}/{registration.json()['id']}"
            catalog = await client.post(f"{connector}/discover")
            assert catalog.status_code == 200, catalog.text
            assert {row["name"] for row in catalog.json()["tools"]} == {"draft_deadline_email", "export_deadline_calendar"}
            tool = f"{connector}/tools/export_deadline_calendar"
            denied = await client.post(f"{tool}/permissions", json={"bot_slug": "research", "scope": "read"})
            assert denied.status_code == 422, denied.text
            assert (await client.post(f"{tool}/permissions", json={"bot_slug": "research", "scope": "write"})).status_code == 200
            response = await client.post(f"{tool}/call", json={
                "bot_slug": "research", "arguments": {"deadlines": [{"date": "2026-12-14", "label": "核对截止日"}]},
            })
            assert response.json()["status"] == "pending_approval", response.text
            approval = await client.post(f"{base}/approvals/{response.json()['approval_id']}", json={"decision": "approve"})
            assert approval.json()["status"] == "completed", approval.text
            assert "BEGIN:VCALENDAR" in json.dumps(approval.json())
            assert "DTSTART;VALUE=DATE:20261214" in json.dumps(approval.json())


async def test_notification_encryption_deduplication_and_pairing_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_CONNECTOR_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DEVICE_PAIRING_SECRET", "configured-private-pairing-key-for-test")
    monkeypatch.setenv("REMOTE_CONTROL_PUBLIC_BASE_URL", "https://legal.example.com")
    monkeypatch.setenv("REMOTE_CONTROL_ALLOWED_HOSTS", "legal.example.com")
    monkeypatch.setenv("REMOTE_CONTROL_TRUSTED_PROXY_IPS", "127.0.0.1")
    sent = []
    monkeypatch.setattr(notifications, "_send", lambda provider, config, summary: sent.append((provider, summary)))
    async with running_app(tmp_path / "notifications.db", fake_llm=False) as client:
        diagnostics = await client.get("/api/pairing/diagnostics")
        assert diagnostics.status_code == 200, diagnostics.text
        assert diagnostics.json()["configuration_ready"] is True
        assert "configured-private-pairing-key-for-test" not in diagnostics.text
        target = await client.put("/api/notifications/webhook", json={
            "url": "https://notify.example.com/push", "enabled": True, "token": "private-notify-token",
        })
        assert target.status_code == 200, target.text
        case_id = (await client.post("/api/cases", json={"title": "隐私测试"})).json()["id"]
        with session() as db:
            ciphertext = db.get(NotificationTarget, "webhook").encrypted_config
            assert "private-notify-token" not in ciphertext
            for _ in range(2):
                notify_user(db, case_id, "法定期间提醒：涉密案卷内容不能外发", dedupe_key="deadline-test")
        async with asyncio.timeout(5):
            while True:
                with session() as db:
                    delivery = db.exec(select(NotificationDelivery)).first()
                    if delivery and delivery.status == "delivered":
                        break
                await asyncio.sleep(0.05)
        assert len(sent) == 1 and sent[0][0] == "webhook"
        assert "涉密案卷内容" not in sent[0][1]
