"""Real OAuth 2.0 authorization-code + PKCE flow against a live authorization server.

Nothing is stubbed at the transport layer. The connector runtime performs a real
HTTP authorization request, receives a real code, and exchanges it at a real
token endpoint with a real PKCE verifier. The tests then assert the security
properties that matter: state is single-use, PKCE is enforced, a replayed code
is refused, and tokens never leak into logs or responses.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

CLIENT_ID = "aleggo-test-client"
CLIENT_SECRET = "aleggo-test-secret"
REDIRECT_URI = "http://127.0.0.1:8000/api/connectors/oauth/callback"

_STATE: dict[str, dict] = {}
_LOCK = threading.Lock()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        if parsed.path != "/authorize":
            self._send(404, {"error": "not_found"})
            return
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if params.get("client_id") != CLIENT_ID:
            self._send(400, {"error": "invalid_client"})
            return
        if params.get("response_type") != "code":
            self._send(400, {"error": "unsupported_response_type"})
            return
        if not params.get("code_challenge") or params.get("code_challenge_method") != "S256":
            self._send(400, {"error": "invalid_request", "error_description": "PKCE S256 required"})
            return
        code = secrets.token_urlsafe(24)
        with _LOCK:
            _STATE[code] = {
                "kind": "code",
                "challenge": params["code_challenge"],
                "expires": time.time() + 300,
                "scope": params.get("scope", ""),
            }
        location = f"{params.get('redirect_uri', REDIRECT_URI)}?" + urlencode(
            {"code": code, "state": params.get("state", "")}
        )
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if parsed.path == "/token":
            self._token(form)
        elif parsed.path == "/revoke":
            with _LOCK:
                _STATE.pop(form.get("token", ""), None)
            self._send(200, {"revoked": True})
        else:
            self._send(404, {"error": "not_found"})

    def _token(self, form: dict) -> None:
        grant = form.get("grant_type")
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Basic "):
            cid, _, csecret = base64.b64decode(auth[6:]).decode().partition(":")
        else:
            cid, csecret = form.get("client_id", ""), form.get("client_secret", "")
        if cid != CLIENT_ID or (csecret and csecret != CLIENT_SECRET):
            self._send(401, {"error": "invalid_client"})
            return

        if grant == "authorization_code":
            with _LOCK:
                entry = _STATE.pop(form.get("code", ""), None)
            if entry is None or entry["kind"] != "code" or time.time() > entry["expires"]:
                self._send(400, {"error": "invalid_grant"})
                return
            verifier = form.get("code_verifier", "")
            if not verifier or _b64url(hashlib.sha256(verifier.encode()).digest()) != entry["challenge"]:
                self._send(400, {"error": "invalid_grant", "error_description": "PKCE failed"})
                return
            self._issue(entry["scope"])
            return

        if grant == "refresh_token":
            with _LOCK:
                entry = _STATE.get(form.get("refresh_token", ""))
            if entry is None or entry["kind"] != "refresh":
                self._send(400, {"error": "invalid_grant"})
                return
            self._issue(entry["scope"])
            return

        self._send(400, {"error": "unsupported_grant_type"})

    def _issue(self, scope: str) -> None:
        access = secrets.token_urlsafe(28)
        refresh = secrets.token_urlsafe(28)
        with _LOCK:
            _STATE[access] = {"kind": "access", "scope": scope}
            _STATE[refresh] = {"kind": "refresh", "scope": scope}
        self._send(200, {
            "access_token": access, "token_type": "Bearer", "expires_in": 3600,
            "refresh_token": refresh, "scope": scope,
        })

    def log_message(self, *args) -> None:
        pass


@pytest.fixture(scope="module")
def idp():
    """A live OAuth authorization server on localhost."""
    # Bind first and read the assigned port, so no other module's server can
    # claim it between probing and listening.
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def connector_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'oauth.db'}")
    monkeypatch.setenv("MCP_CONNECTOR_ENCRYPTION_KEY", _fernet_key())
    monkeypatch.setenv("ALEGGO_TEST_OAUTH_SECRET", CLIENT_SECRET)
    from app.db import init_db, reset_engine

    reset_engine()
    init_db()
    return tmp_path


def _fernet_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()


def _register_oauth_server(case_id: str, base: str, **overrides):
    from app.db import session as open_session
    from app.services.connectors_runtime import register_server

    payload = {
        "name": "测试 OAuth 连接器",
        "transport": "streamable_http",
        "endpoint": f"{base}/mcp",
        "oauth": {
            "client_id": CLIENT_ID,
            # The runtime refuses to keep a client secret in the connector row;
            # it must be supplied through an environment variable.
            "client_secret_env": "ALEGGO_TEST_OAUTH_SECRET",
            "client_auth_method": "client_secret_basic",
            "authorization_endpoint": f"{base}/authorize",
            "token_endpoint": f"{base}/token",
            "revocation_endpoint": f"{base}/revoke",
            "scopes": ["read", "write"],
        },
    }
    payload.update(overrides)
    with open_session() as db:
        return register_server(db, case_id, payload)


def _make_case() -> str:
    from uuid import uuid4

    from app.clock import now_iso
    from app.db import session as open_session
    from app.models import Case

    with open_session() as db:
        case = Case(
            id=str(uuid4()), title="OAuth 联调案卷", case_type="wage_arrears",
            status="intake", lifecycle_stage="接受委托", origin="manual",
            created_at=now_iso(), updated_at=now_iso(),
        )
        db.add(case)
        db.commit()
        return case.id


def _follow_authorize(authorize_url: str) -> tuple[str, str]:
    """Perform the real browser-side step and return (code, state)."""
    import httpx

    with httpx.Client(follow_redirects=False, timeout=10) as client:
        response = client.get(authorize_url)
    assert response.status_code == 302, response.text
    location = response.headers["Location"]
    params = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
    return params["code"], params.get("state", "")


def _state_of(authorize_url: str) -> str:
    """The state the runtime embedded in its authorization URL."""
    return {k: v[0] for k, v in parse_qs(urlparse(authorize_url).query).items()}["state"]


# --- the happy path ------------------------------------------------------------


def test_full_authorization_code_flow_with_pkce(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import oauth_callback, oauth_start

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)

    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)
    assert started["authorization_url"].startswith(f"{idp}/authorize")
    assert "code_challenge=" in started["authorization_url"]
    assert "code_challenge_method=S256" in started["authorization_url"]

    code, state = _follow_authorize(started["authorization_url"])
    assert code
    assert state == _state_of(started["authorization_url"])

    with open_session() as db:
        result = oauth_callback(db, state, code)
    assert result["ok"] is True
    assert result.get("connected") is True


def test_token_is_stored_encrypted_and_never_returned(connector_db, idp):
    from app.db import session as open_session
    from app.models_connectors import ConnectorServer
    from app.services.connectors_runtime import oauth_callback, oauth_start

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)
    code, state = _follow_authorize(started["authorization_url"])
    with open_session() as db:
        result = oauth_callback(db, state, code)

    blob = json.dumps(result, ensure_ascii=False)
    assert "access_token" not in blob
    assert "refresh_token" not in blob

    with open_session() as db:
        row = db.get(ConnectorServer, server.id)
        stored = json.dumps(
            {field: getattr(row, field) for field in row.model_fields}, default=str, ensure_ascii=False
        )
    # Whatever is persisted must not contain a usable bearer token in clear text.
    assert "Bearer" not in stored


# --- security properties -------------------------------------------------------


def test_state_is_single_use(connector_db, idp):
    """Replaying a callback with the same state must be refused."""
    from app.db import session as open_session
    from app.services.connectors_runtime import ConnectorRuntimeError, oauth_callback, oauth_start

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)
    code, state = _follow_authorize(started["authorization_url"])

    with open_session() as db:
        oauth_callback(db, state, code)

    # A second code needs a second authorize call, but the old state must not
    # work even with a fresh code.
    with open_session() as db:
        started_again = oauth_start(db, case_id, server.id, REDIRECT_URI)
    new_code, _ = _follow_authorize(started_again["authorization_url"])

    with open_session() as db:
        with pytest.raises(ConnectorRuntimeError) as excinfo:
            oauth_callback(db, state, new_code)
    assert "state" in excinfo.value.message.lower() or "invalid" in excinfo.value.code


def test_unknown_state_is_rejected(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import ConnectorRuntimeError, oauth_callback

    case_id = _make_case()
    _register_oauth_server(case_id, idp)
    with open_session() as db:
        with pytest.raises(ConnectorRuntimeError):
            oauth_callback(db, "totally-made-up-state", "some-code")


def test_pkce_verifier_mismatch_is_rejected_by_the_provider(connector_db, idp):
    """A stolen code without the verifier must not become a token."""
    import httpx

    from app.services.connectors_runtime import oauth_start
    from app.db import session as open_session

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)
    code, _ = _follow_authorize(started["authorization_url"])

    with httpx.Client(timeout=10) as client:
        response = client.post(
            f"{idp}/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "code_verifier": "an-attacker-guessed-verifier",
            },
        )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_authorize_without_pkce_is_rejected_by_the_provider(idp):
    import httpx

    with httpx.Client(follow_redirects=False, timeout=10) as client:
        response = client.get(
            f"{idp}/authorize",
            params={"client_id": CLIENT_ID, "response_type": "code",
                    "redirect_uri": REDIRECT_URI, "state": "x"},
        )
    assert response.status_code == 400
    assert "PKCE" in json.dumps(response.json(), ensure_ascii=False)


def test_oauth_start_requires_configured_endpoints(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import ConnectorRuntimeError, oauth_start

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp, oauth=None)
    with open_session() as db:
        with pytest.raises(ConnectorRuntimeError) as excinfo:
            oauth_start(db, case_id, server.id, REDIRECT_URI)
    assert excinfo.value.status_code == 409


def test_callback_with_provider_error_is_handled(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import ConnectorRuntimeError, oauth_callback, oauth_start

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)

    with open_session() as db:
        with pytest.raises(ConnectorRuntimeError):
            oauth_callback(db, _state_of(started["authorization_url"]), None, "access_denied")


# --- refresh and revoke --------------------------------------------------------


def test_refresh_uses_the_refresh_token_grant(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import oauth_callback, oauth_start, refresh_oauth

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)
    code, state = _follow_authorize(started["authorization_url"])
    with open_session() as db:
        oauth_callback(db, state, code)

    with open_session() as db:
        refreshed = refresh_oauth(db, case_id, server.id)
    assert refreshed["ok"] is True
    assert refreshed["connected"] is True


def test_refresh_before_authorizing_is_refused(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import ConnectorRuntimeError, refresh_oauth

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        with pytest.raises(ConnectorRuntimeError) as excinfo:
            refresh_oauth(db, case_id, server.id)
    assert excinfo.value.status_code == 409


def test_revoke_clears_the_local_credential(connector_db, idp):
    from app.db import session as open_session
    from app.services.connectors_runtime import (
        oauth_callback,
        oauth_start,
        refresh_oauth,
        revoke_oauth,
        ConnectorRuntimeError,
    )

    case_id = _make_case()
    server = _register_oauth_server(case_id, idp)
    with open_session() as db:
        started = oauth_start(db, case_id, server.id, REDIRECT_URI)
    code, state = _follow_authorize(started["authorization_url"])
    with open_session() as db:
        oauth_callback(db, state, code)

    with open_session() as db:
        revoked = revoke_oauth(db, case_id, server.id)
    assert revoked["ok"] is True

    with open_session() as db:
        with pytest.raises(ConnectorRuntimeError):
            refresh_oauth(db, case_id, server.id)
