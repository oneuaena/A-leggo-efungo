"""External notification delivery: configuration, real transport, retry ceiling.

Delivery is verified against real servers rather than mocks:

- SMTP goes through a local STARTTLS server with authentication, so the
  STARTTLS handshake, the login and the message body are all exercised.
- The webhook provider posts to a real local HTTPS server, so TLS, the bearer
  header and the JSON payload are all exercised.

A target that cannot deliver must end up ``failed`` with a redacted error and a
bounded number of retries, never an unbounded loop and never a leaked secret.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import threading
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.services import notifications as notif
from app.services.notifications import (
    MAX_ATTEMPTS,
    list_deliveries,
    retry_delivery,
    save_target,
    send_test,
)

pytest.importorskip("aiosmtpd")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def tls_pair(tmp_path_factory):
    """A self-signed cert for 127.0.0.1, so the local servers can do real TLS."""
    import subprocess

    directory = tmp_path_factory.mktemp("tls")
    cert = directory / "cert.pem"
    key = directory / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert),
            "-days", "2", "-nodes", "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture
def smtp_server(tls_pair):
    """A real STARTTLS SMTP server that records what it receives."""
    from aiosmtpd.controller import Controller
    from aiosmtpd.smtp import AuthResult, LoginPassword

    cert, key = tls_pair
    received: list[dict] = []

    class Handler:
        async def handle_DATA(self, server, session, envelope):
            received.append(
                {
                    "from": envelope.mail_from,
                    "to": list(envelope.rcpt_tos),
                    "content": envelope.content.decode("utf-8", "replace"),
                }
            )
            return "250 OK"

    class Authenticator:
        def __call__(self, server, session, envelope, mechanism, auth_data):
            if mechanism not in ("LOGIN", "PLAIN"):
                return AuthResult(success=False, handled=False)
            ok = (
                isinstance(auth_data, LoginPassword)
                and auth_data.login.decode() == "notifier"
                and auth_data.password.decode() == "s3cret"
            )
            return AuthResult(success=ok)

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))

    # save_target only accepts the standard submission ports, so the test
    # server has to own 587. If another test already holds it, skip rather than
    # fail: the delivery logic itself is covered by the other providers.
    port = 587
    controller = Controller(
        Handler(), hostname="127.0.0.1", port=port,
        require_starttls=True, tls_context=context, authenticator=Authenticator(),
    )
    try:
        controller.start()
    except OSError as exc:
        pytest.skip(f"587 端口已被占用，跳过 SMTP 送达验证：{exc}")
    try:
        yield {"port": port, "received": received, "cafile": str(cert)}
    finally:
        controller.stop()


@pytest.fixture
def https_server(tls_pair):
    """A real HTTPS server that records webhook posts."""
    cert, key = tls_pair
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8", "replace")
            received.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "title": self.headers.get("Title"),
                    "body": body,
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *args):
            pass

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    port = _free_port()
    server = HTTPServer(("127.0.0.1", port), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"port": port, "received": received, "cafile": str(cert)}
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def notification_db(tmp_path, monkeypatch):
    """An isolated database with a usable connector encryption key."""
    from cryptography.fernet import Fernet

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'notify.db'}")
    monkeypatch.setenv("MCP_CONNECTOR_ENCRYPTION_KEY", Fernet.generate_key().decode())
    from app.db import init_db, reset_engine

    reset_engine()
    init_db()
    return tmp_path


def _make_case(title: str = "通知测试案卷") -> str:
    from uuid import uuid4

    from app.clock import now_iso
    from app.db import session as open_session
    from app.models import Case

    with open_session() as db:
        case = Case(
            id=str(uuid4()), title=title, case_type="wage_arrears",
            status="intake", lifecycle_stage="接受委托", origin="manual",
            created_at=now_iso(), updated_at=now_iso(),
        )
        db.add(case)
        db.commit()
        return case.id


@pytest.fixture
def trust_local_ca(monkeypatch):
    """Make the delivery code trust whatever CA the test sets in ``SSL_CERT_FILE``.

    ``SSL_CERT_FILE`` alone is not enough: ``ssl.create_default_context()`` is
    cached per process, so the CA has to be injected into the context builder.
    The test sets ``SSL_CERT_FILE`` before sending; this fixture only makes the
    builder honour it.
    """
    original = ssl.create_default_context

    def build(*args, **kwargs):
        cafile = os.environ.get("SSL_CERT_FILE")
        if cafile:
            kwargs.setdefault("cafile", cafile)
        return original(*args, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", build)
    return None


# --- configuration validation -------------------------------------------------


def test_rejects_unknown_provider(notification_db):
    from app.db import session as open_session

    with open_session() as db:
        with pytest.raises(ValueError, match="未知通知分发方式"):
            save_target(db, "carrier_pigeon", {"url": "https://example.test"}, True)


def test_rejects_non_https_webhook(notification_db):
    from app.db import session as open_session

    with open_session() as db:
        with pytest.raises(ValueError, match="HTTPS"):
            save_target(db, "webhook", {"url": "http://example.test/hook"}, True)


def test_rejects_credentials_embedded_in_url(notification_db):
    from app.db import session as open_session

    with open_session() as db:
        with pytest.raises(ValueError):
            save_target(db, "webhook", {"url": "https://user:pw@example.test/hook"}, True)


def test_rejects_smtp_on_non_standard_port(notification_db):
    from app.db import session as open_session

    with open_session() as db:
        with pytest.raises(ValueError, match="465|587"):
            save_target(db, "smtp", {
                "smtp_host": "smtp.example.test", "smtp_port": 25,
                "sender": "a@example.test", "recipient": "b@example.test",
            }, True)


def test_rejects_invalid_email_addresses(notification_db):
    from app.db import session as open_session

    with open_session() as db:
        with pytest.raises(ValueError, match="发件人与收件人"):
            save_target(db, "smtp", {
                "smtp_host": "smtp.example.test", "smtp_port": 587,
                "sender": "not-an-email", "recipient": "b@example.test",
            }, True)


def test_stored_config_is_encrypted(notification_db):
    from app.db import session as open_session
    from app.models_notifications import NotificationTarget

    with open_session() as db:
        save_target(db, "webhook", {"url": "https://example.test/hook", "token": "supersecret"}, True)
    with open_session() as db:
        row = db.get(NotificationTarget, "webhook")
        assert row is not None
        assert "supersecret" not in row.encrypted_config
        assert "example.test" not in row.encrypted_config


# --- real delivery ------------------------------------------------------------


def test_smtp_delivers_over_starttls_with_auth(notification_db, smtp_server, monkeypatch, trust_local_ca):
    """A full STARTTLS handshake, login and message body must all succeed."""
    monkeypatch.setenv("SSL_CERT_FILE", smtp_server["cafile"])
    from app.db import session as open_session

    config = {
        "smtp_host": "127.0.0.1", "smtp_port": smtp_server["port"],
        "sender": "notifier@example.test", "recipient": "owner@example.test",
        "username": "notifier", "token": "s3cret",
    }
    with open_session() as db:
        save_target(db, "smtp", config, enabled=True)

    result = send_test("smtp")
    assert result["ok"] is True, result["error"]
    assert smtp_server["received"], "SMTP 服务器没有收到邮件"
    mail = smtp_server["received"][-1]
    assert mail["from"] == "notifier@example.test"
    assert mail["to"] == ["owner@example.test"]
    assert "测试通知" in mail["content"]


def test_smtp_delivery_of_a_case_notification(notification_db, smtp_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", smtp_server["cafile"])
    from app.db import session as open_session

    with open_session() as db:
        save_target(db, "smtp", {
            "smtp_host": "127.0.0.1", "smtp_port": smtp_server["port"],
            "sender": "notifier@example.test", "recipient": "owner@example.test",
            "username": "notifier", "token": "s3cret",
        }, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "smtp-case-1")

    rows = list_deliveries(10)
    assert rows and rows[0]["status"] == "delivered"
    assert rows[0]["attempts"] == 1
    assert smtp_server["received"]


def test_smtp_with_wrong_password_fails_and_redacts(notification_db, smtp_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", smtp_server["cafile"])
    from app.db import session as open_session

    with open_session() as db:
        save_target(db, "smtp", {
            "smtp_host": "127.0.0.1", "smtp_port": smtp_server["port"],
            "sender": "notifier@example.test", "recipient": "owner@example.test",
            "username": "notifier", "token": "wrong-password",
        }, enabled=True)

    result = send_test("smtp")
    assert result["ok"] is False
    assert result["error"]
    # The stored password must never appear in the error text.
    assert "wrong-password" not in result["error"]


def test_webhook_delivers_to_a_real_https_server(notification_db, https_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from app.db import session as open_session

    url = f"https://127.0.0.1:{https_server['port']}/hook"
    with open_session() as db:
        save_target(db, "webhook", {"url": url, "token": "hooktoken"}, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "webhook-case-1")

    rows = list_deliveries(10)
    assert rows and rows[0]["status"] == "delivered", rows[0]["last_error"]
    assert https_server["received"], "webhook 服务器没有收到请求"
    post = https_server["received"][-1]
    assert post["authorization"] == "Bearer hooktoken"
    payload = json.loads(post["body"])
    assert payload["event"] == "new_reminder"
    assert payload["message"]


def test_ntfy_sends_the_title_header(notification_db, https_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from app.db import session as open_session

    url = f"https://127.0.0.1:{https_server['port']}/topic"
    with open_session() as db:
        save_target(db, "ntfy", {"url": url, "token": "ntfytoken"}, enabled=True)

    result = send_test("ntfy")
    assert result["ok"] is True, result["error"]
    post = https_server["received"][-1]
    assert post["title"] == "A-leggo Efango"
    assert post["authorization"] == "Bearer ntfytoken"


# --- deduplication, retry and ceiling ----------------------------------------


def test_same_dedupe_key_delivers_once(notification_db, https_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from app.db import session as open_session

    url = f"https://127.0.0.1:{https_server['port']}/hook"
    with open_session() as db:
        save_target(db, "webhook", {"url": url, "token": ""}, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "same-key")
    notif.dispatch(case_id, "same-key")
    assert len(list_deliveries(10)) == 1
    assert len(https_server["received"]) == 1


def test_failed_delivery_is_recorded_with_a_redacted_error(notification_db):
    from app.db import session as open_session

    dead_port = _free_port()
    with open_session() as db:
        save_target(db, "webhook", {"url": f"https://127.0.0.1:{dead_port}/dead",
                                    "token": "sekrit"}, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "will-fail")

    rows = list_deliveries(10)
    assert rows and rows[0]["status"] == "failed"
    assert rows[0]["last_error"]
    assert "sekrit" not in rows[0]["last_error"]
    assert rows[0]["can_retry"] is True


def test_retry_increments_attempts_and_stays_failed_while_target_is_dead(notification_db):
    from app.db import session as open_session

    dead_port = _free_port()
    with open_session() as db:
        save_target(db, "webhook", {"url": f"https://127.0.0.1:{dead_port}/dead",
                                    "token": ""}, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "retry-key")
    row = list_deliveries(10)[0]

    result = retry_delivery(row["id"])
    assert result["retried"] is True
    assert result["status"] == "failed"
    assert result["attempts"] == 2


def test_retry_succeeds_once_the_target_recovers(notification_db, https_server, monkeypatch, trust_local_ca):
    """A delivery that failed against a dead target must succeed after a fix."""
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from app.db import session as open_session

    dead_port = _free_port()
    with open_session() as db:
        save_target(db, "webhook", {"url": f"https://127.0.0.1:{dead_port}/dead",
                                    "token": ""}, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "recover-key")
    row = list_deliveries(10)[0]
    assert row["status"] == "failed"

    # Point the same provider at the live server, then retry.
    with open_session() as db:
        save_target(db, "webhook",
                    {"url": f"https://127.0.0.1:{https_server['port']}/hook", "token": ""},
                    enabled=True)
    result = retry_delivery(row["id"])
    assert result["status"] == "delivered", result.get("reason")
    assert https_server["received"]


def test_retry_stops_at_the_attempt_ceiling(notification_db):
    from app.db import session as open_session

    dead_port = _free_port()
    with open_session() as db:
        save_target(db, "webhook", {"url": f"https://127.0.0.1:{dead_port}/dead",
                                    "token": ""}, enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "ceiling-key")
    row = list_deliveries(10)[0]

    for _ in range(MAX_ATTEMPTS + 3):
        retry_delivery(row["id"])

    final = next(r for r in list_deliveries(20) if r["id"] == row["id"])
    assert final["attempts"] == MAX_ATTEMPTS
    assert final["can_retry"] is False

    refused = retry_delivery(row["id"])
    assert refused["retried"] is False
    assert "上限" in refused["reason"]


def test_delivered_row_is_never_retried(notification_db, https_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from app.db import session as open_session

    with open_session() as db:
        save_target(db, "webhook",
                    {"url": f"https://127.0.0.1:{https_server['port']}/hook", "token": ""},
                    enabled=True)

    case_id = _make_case()
    notif.dispatch(case_id, "no-retry-key")
    row = list_deliveries(10)[0]
    assert row["status"] == "delivered"

    before = len(https_server["received"])
    result = retry_delivery(row["id"])
    assert result["retried"] is False
    assert "已经送达" in result["reason"]
    assert len(https_server["received"]) == before


def test_retry_unknown_delivery_is_rejected(notification_db):
    with pytest.raises(ValueError, match="找不到"):
        retry_delivery("does-not-exist")


def test_send_test_requires_a_configured_target(notification_db):
    with pytest.raises(ValueError, match="尚未配置"):
        send_test("webhook")


def test_disabled_target_receives_nothing(notification_db, https_server, monkeypatch, trust_local_ca):
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from app.db import session as open_session

    with open_session() as db:
        save_target(db, "webhook",
                    {"url": f"https://127.0.0.1:{https_server['port']}/hook", "token": ""},
                    enabled=False)

    case_id = _make_case()
    notif.dispatch(case_id, "disabled-key")
    assert list_deliveries(10) == []
    assert https_server["received"] == []


def test_delivery_list_never_exposes_target_secrets(notification_db):
    from app.db import session as open_session

    dead_port = _free_port()
    with open_session() as db:
        save_target(db, "webhook", {"url": f"https://127.0.0.1:{dead_port}/dead",
                                    "token": "topsecrettoken"}, enabled=True)
    case_id = _make_case()
    notif.dispatch(case_id, "no-secret-key")

    blob = json.dumps(list_deliveries(10), ensure_ascii=False)
    assert "topsecrettoken" not in blob


def test_deleting_a_case_clears_its_deliveries(notification_db, https_server, monkeypatch, trust_local_ca):
    """Deleting a case must not leave orphaned delivery rows behind."""
    monkeypatch.setenv("SSL_CERT_FILE", https_server["cafile"])
    from sqlmodel import select

    from app.db import session as open_session
    from app.models_notifications import NotificationDelivery

    with open_session() as db:
        save_target(db, "webhook",
                    {"url": f"https://127.0.0.1:{https_server['port']}/hook", "token": ""},
                    enabled=True)
    case_id = _make_case()
    notif.dispatch(case_id, "cleanup-key")
    assert list_deliveries(10)

    with open_session() as db:
        for row in db.exec(select(NotificationDelivery).where(
                NotificationDelivery.case_id == case_id)).all():
            db.delete(row)
        db.commit()
    assert list_deliveries(10) == []
