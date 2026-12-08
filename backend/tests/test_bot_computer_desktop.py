"""API and runtime-contract tests for Docker-backed isolated Bot desktops.

The Docker and CUA process boundary is replaced with small in-process doubles;
these tests never pull or start a container image.
"""

from __future__ import annotations

import base64

import pytest

from app.routers import bot_computers
from app.services import bot_computer_runtime as computer_runtime_service
from app.services.bot_computer_runtime import BotComputerRuntime
from app.services.bot_computer_runtime import CUA_SOCKET, DESKTOP_BUILD_CONTEXT
from app.services.device_pairing import ALLOWED_DEVICE_SCOPES, DEFAULT_DEVICE_SCOPES, required_device_scope
from tests.harness import running_app


_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/pL8AAAAASUVORK5CYII="
)


def test_desktop_driver_server_and_backend_client_use_the_same_socket():
    startup = (DESKTOP_BUILD_CONTEXT / "start-cua-driver.sh").read_text(encoding="utf-8")
    assert f"--socket {CUA_SOCKET}" in startup


def _install_mock_docker(monkeypatch):
    """Install a Docker driver fake that stands in for the container CUA process."""
    operations: list[tuple[str, str, str, str | None, dict | None]] = []

    class MockDockerDriver:
        name = "docker"
        runtime_mode = "persistent-container"

        def __init__(self, host=None, image=None):
            del host
            self.image = image or "mock-desktop-image"
            self.binary = "/mock/docker"

        def availability(self):
            return True, "mock rootless Docker"

        def start(self, row):
            operations.append(("start", row.case_id, row.bot_slug, None, None))

        def _state(self, row):
            del row
            return "running"

        def pause(self, row):
            del row

        def resume(self, row):
            del row

        def destroy(self, row):
            del row

        def desktop_screenshot(self, row):
            operations.append(("screenshot", row.case_id, row.bot_slug, None, None))
            return _PNG

        def desktop_call(self, row, tool_name, arguments):
            operations.append(("call", row.case_id, row.bot_slug, tool_name, dict(arguments)))
            return {"tool_name": tool_name, "arguments": dict(arguments), "status": "completed"}

    runtime = BotComputerRuntime(event_callback=None)
    monkeypatch.setattr(computer_runtime_service, "DockerDriver", MockDockerDriver)
    monkeypatch.setattr(bot_computers, "_RUNTIME", runtime)
    return operations


async def _create_case_and_bot(client, *, title: str, bot_name: str) -> tuple[str, str]:
    case_response = await client.post("/api/cases", json={"title": title, "summary": ""})
    assert case_response.status_code == 200, case_response.text
    case_id = case_response.json()["id"]
    bot_response = await client.post(
        f"/api/cases/{case_id}/bots",
        json={
            "name": bot_name,
            "role": "桌面集成测试",
            "mandate": "仅验证当前案卷与 Bot 的桌面操作边界。",
            "tool_allowlist": [],
        },
    )
    assert bot_response.status_code == 200, bot_response.text
    return case_id, bot_response.json()["slug"]


async def _start_computer(client, case_id: str, bot_slug: str) -> None:
    response = await client.post(f"/api/cases/{case_id}/bots/{bot_slug}/computer/start")
    assert response.status_code == 200, response.text
    assert response.json()["computer"]["driver"] == "docker"


@pytest.mark.asyncio
async def test_desktop_screenshot_is_png_and_cua_allowlist_reaches_only_scoped_docker_driver(
    tmp_path, monkeypatch
):
    operations = _install_mock_docker(monkeypatch)
    async with running_app(tmp_path / "desktop-api.db") as client:
        case_id, bot_slug = await _create_case_and_bot(
            client, title="Desktop API", bot_name="Desktop API bot"
        )
        await _start_computer(client, case_id, bot_slug)
        desktop = f"/api/cases/{case_id}/bots/{bot_slug}/computer/desktop"

        screenshot = await client.get(f"{desktop}/screenshot", headers={"Accept": "image/png"})
        assert screenshot.status_code == 200, screenshot.text
        assert screenshot.headers["content-type"].split(";", 1)[0] == "image/png"
        assert screenshot.content == _PNG

        valid_calls = [
            ("click", {"x": 0, "y": 0, "mouse_button": "left", "click_count": 1}),
            ("type_text", {"text": "Review this draft."}),
            ("press_key", {"key": "Return"}),
            ("hotkey", {"keys": ["Control_L", "L"]}),
            ("scroll", {"x": 0, "y": 0, "direction": "down", "pixels": 400}),
        ]
        for tool_name, arguments in valid_calls:
            response = await client.post(
                f"{desktop}/call", json={"tool_name": tool_name, "arguments": arguments}
            )
            assert response.status_code == 200, response.text

        forwarded = [item for item in operations if item[0] == "call"]
        assert forwarded == [
            ("call", case_id, bot_slug, tool_name, arguments)
            for tool_name, arguments in valid_calls
        ]
        assert ("screenshot", case_id, bot_slug, None, None) in operations


@pytest.mark.asyncio
async def test_desktop_call_rejects_bad_coordinates_long_text_and_unknown_tools(tmp_path, monkeypatch):
    operations = _install_mock_docker(monkeypatch)
    async with running_app(tmp_path / "desktop-invalid.db") as client:
        case_id, bot_slug = await _create_case_and_bot(
            client, title="Invalid CUA", bot_name="Invalid CUA bot"
        )
        await _start_computer(client, case_id, bot_slug)
        call_url = f"/api/cases/{case_id}/bots/{bot_slug}/computer/desktop/call"
        invalid_calls = [
            {"tool_name": "click", "arguments": {"x": -1, "y": 0, "mouse_button": "left"}},
            {"tool_name": "click", "arguments": {"x": 100_000, "y": 0, "mouse_button": "left"}},
            {"tool_name": "scroll", "arguments": {"x": 0, "y": -1, "direction": "down", "pixels": 10}},
            {"tool_name": "type_text", "arguments": {"text": "x" * 4_001}},
            {"tool_name": "exec", "arguments": {"argv": ["id"]}},
        ]
        for payload in invalid_calls:
            response = await client.post(call_url, json=payload)
            assert response.status_code in {400, 422}, response.text

        assert not [item for item in operations if item[0] == "call"], (
            "invalid desktop requests must be rejected before reaching the CUA driver"
        )


@pytest.mark.asyncio
async def test_desktop_routes_enforce_case_and_bot_pair_boundaries(tmp_path, monkeypatch):
    operations = _install_mock_docker(monkeypatch)
    async with running_app(tmp_path / "desktop-scope.db") as client:
        case_a, bot_a = await _create_case_and_bot(client, title="Desktop A", bot_name="Bot A")
        case_b, bot_b = await _create_case_and_bot(client, title="Desktop B", bot_name="Bot B")
        await _start_computer(client, case_a, bot_a)
        await _start_computer(client, case_b, bot_b)

        wrong_case_screenshot = await client.get(
            f"/api/cases/{case_b}/bots/{bot_a}/computer/desktop/screenshot"
        )
        wrong_case_call = await client.post(
            f"/api/cases/{case_a}/bots/{bot_b}/computer/desktop/call",
            json={"tool_name": "click", "arguments": {"x": 0, "y": 0}},
        )
        assert wrong_case_screenshot.status_code == 404
        assert wrong_case_call.status_code == 404

        valid_a = await client.post(
            f"/api/cases/{case_a}/bots/{bot_a}/computer/desktop/call",
            json={"tool_name": "press_key", "arguments": {"key": "Return"}},
        )
        valid_b = await client.post(
            f"/api/cases/{case_b}/bots/{bot_b}/computer/desktop/call",
            json={"tool_name": "press_key", "arguments": {"key": "Escape"}},
        )
        assert valid_a.status_code == valid_b.status_code == 200
        assert [item[1:3] for item in operations if item[0] == "call"] == [
            (case_a, bot_a),
            (case_b, bot_b),
        ]


@pytest.mark.asyncio
async def test_desktop_requires_docker_and_fails_closed_without_docker_or_bwrap(tmp_path, monkeypatch):
    class MissingDocker:
        name = "docker"
        runtime_mode = "persistent-container"
        image = "mock-desktop-image"

        def __init__(self, *args, **kwargs):
            pass

        def availability(self):
            return False, "mock Docker daemon unavailable"

    class MissingBubblewrap:
        name = "bwrap"
        runtime_mode = "isolated-per-command"
        binary = None

        def __init__(self, root=None):
            del root

    runtime = BotComputerRuntime(event_callback=None)
    monkeypatch.setattr(computer_runtime_service, "DockerDriver", MissingDocker)
    monkeypatch.setattr(computer_runtime_service, "BubblewrapDriver", MissingBubblewrap)
    monkeypatch.setattr(bot_computers, "_RUNTIME", runtime)

    async with running_app(tmp_path / "desktop-unavailable.db") as client:
        case_id, bot_slug = await _create_case_and_bot(
            client, title="Desktop unavailable", bot_name="No runtime bot"
        )
        response = await client.post(f"/api/cases/{case_id}/bots/{bot_slug}/computer/start")
        assert response.status_code == 503


@pytest.mark.asyncio
async def test_desktop_screenshot_is_unavailable_on_bubblewrap_runtime(tmp_path, monkeypatch):
    class MissingDocker:
        name = "docker"
        runtime_mode = "persistent-container"

        def __init__(self, *args, **kwargs):
            pass

        def availability(self):
            return False, "mock Docker daemon unavailable"

    class MockBubblewrapDriver:
        name = "bwrap"
        runtime_mode = "isolated-per-command"
        binary = "/mock/bwrap"

        def __init__(self, root=None):
            del root

        def start(self, row):
            del row

    runtime = BotComputerRuntime(event_callback=None)
    monkeypatch.setattr(computer_runtime_service, "DockerDriver", MissingDocker)
    monkeypatch.setattr(computer_runtime_service, "BubblewrapDriver", MockBubblewrapDriver)
    monkeypatch.setattr(bot_computers, "_RUNTIME", runtime)

    async with running_app(tmp_path / "desktop-bwrap.db") as client:
        case_id, bot_slug = await _create_case_and_bot(
            client, title="Bwrap desktop", bot_name="Bwrap bot"
        )
        started = await client.post(f"/api/cases/{case_id}/bots/{bot_slug}/computer/start")
        assert started.status_code == 200, started.text
        assert started.json()["computer"]["driver"] == "bwrap"
        screenshot = await client.get(
            f"/api/cases/{case_id}/bots/{bot_slug}/computer/desktop/screenshot"
        )
        assert screenshot.status_code == 503


def test_remote_desktop_routes_require_separate_read_and_control_scopes():
    screenshot_path = "/api/cases/case-a/bots/research/computer/desktop/screenshot"
    call_path = "/api/cases/case-a/bots/research/computer/desktop/call"

    assert "computer:read" in ALLOWED_DEVICE_SCOPES
    assert "computer:control" in ALLOWED_DEVICE_SCOPES
    assert "computer:read" in DEFAULT_DEVICE_SCOPES
    assert "computer:control" not in DEFAULT_DEVICE_SCOPES
    assert required_device_scope("GET", screenshot_path) == "computer:read"
    assert required_device_scope("POST", call_path) == "computer:control"
    assert required_device_scope("POST", screenshot_path) is None
    assert required_device_scope("GET", call_path) is None


async def test_human_takeover_denies_bot_input_until_released(tmp_path, monkeypatch):
    from app.db import session
    from app.services.bot_computer_runtime import ComputerConflict

    _install_mock_docker(monkeypatch)
    async with running_app(tmp_path / "desktop-takeover.db") as client:
        case_id, bot_slug = await _create_case_and_bot(client, title="接管", bot_name="Takeover")
        await _start_computer(client, case_id, bot_slug)
        desktop = f"/api/cases/{case_id}/bots/{bot_slug}/computer/desktop"
        with session() as db:
            bot_computers._RUNTIME.set_tools_enabled(db, case_id, bot_slug, True)
        call = {"tool_name": "press_key", "arguments": {"key": "Escape"}, "require_human": True}
        assert (await client.post(f"{desktop}/call", json=call)).status_code == 409
        assert (await client.put(f"{desktop}/control", json={"control": "human"})).json() == {"control": "human"}
        with session() as db, pytest.raises(ComputerConflict, match="人工接管"):
            bot_computers._RUNTIME.desktop_call_for_bot(db, case_id, bot_slug, "press_key", {"key": "Escape"})
        assert (await client.post(f"{desktop}/call", json=call)).status_code == 200
        assert (await client.put(f"{desktop}/control", json={"control": "bot"})).status_code == 200
        with session() as db:
            result = bot_computers._RUNTIME.desktop_call_for_bot(db, case_id, bot_slug, "press_key", {"key": "Escape"})
            assert result["status"] == "completed"
