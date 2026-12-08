"""API-level lifecycle and streamed command coverage for Bot computers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.routers import bot_computers
from app.services import bot_computer_runtime
from app.services.bot_computer_runtime import BotComputerRuntime, BubblewrapDriver
from tests.harness import running_app


@pytest.mark.asyncio
async def test_bot_computer_api_case_bot_file_execution_stream_and_lifecycle(tmp_path, monkeypatch):
    workspace_root = tmp_path / "isolated-bot-workspaces"
    driver = BubblewrapDriver(workspace_root)
    if not driver.binary:
        pytest.skip("BubblewrapDriver unavailable: `bwrap` executable is not installed")

    runtime = BotComputerRuntime(event_callback=bot_computers._status_event)
    runtime.workspace_root = Path(workspace_root)
    monkeypatch.setattr(runtime, "_choose_driver", lambda: driver)
    monkeypatch.setattr(bot_computers, "_RUNTIME", runtime)

    async with running_app(tmp_path / "bot-computer-api.db") as client:
        created = await client.post("/api/cases", json={"title": "Bot computer API", "summary": ""})
        assert created.status_code == 200, created.text
        case_id = created.json()["id"]

        bot_response = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "隔离工作区测试专员",
                "role": "工作区 API 验证",
                "mandate": "仅验证隔离电脑接口生命周期。",
                "tool_allowlist": [],
            },
        )
        assert bot_response.status_code == 200, bot_response.text
        bot_slug = bot_response.json()["slug"]

        base = f"/api/cases/{case_id}/bots/{bot_slug}/computer"
        start = await client.post(f"{base}/start")
        assert start.status_code == 200, start.text
        computer = start.json()["computer"]
        assert computer["driver"] == "bwrap"
        assert computer["runtime_mode"] == "isolated-per-command"
        assert computer["status"] == "running"

        content = "import time\nprint('stream-first', flush=True)\ntime.sleep(0.35)\nprint('stream-second', flush=True)\n"
        write = await client.post(f"{base}/files", json={"path": "reports/runner.py", "content": content})
        assert write.status_code == 200, write.text
        assert write.json()["file"]["path"] == "reports/runner.py"

        read = await client.get(f"{base}/files/reports/runner.py")
        assert read.status_code == 200, read.text
        assert read.json()["file"]["content"] == content

        execution = await client.post(
            f"{base}/exec",
            json={"argv": ["python3", "reports/runner.py"], "timeout_seconds": 10},
        )
        assert execution.status_code == 200, execution.text
        job_id = execution.json()["job"]["id"]

        async with client.stream("GET", f"{base}/exec/{job_id}/stream") as response:
            assert response.status_code == 200
            stream_body = (await response.aread()).decode("utf-8")

        updates = []
        for line in stream_body.splitlines():
            if line.startswith("data: "):
                updates.append(json.loads(line.removeprefix("data: ")))
        assert updates, stream_body
        assert any("stream-first" in item["stdout"] for item in updates)
        assert any("stream-second" in item["stdout"] for item in updates)
        assert updates[-1]["job"]["status"] == "completed"
        assert updates[-1]["job"]["exit_code"] == 0

        pause = await client.post(f"{base}/pause")
        assert pause.status_code == 200, pause.text
        assert pause.json()["computer"]["status"] == "paused"

        resume = await client.post(f"{base}/resume")
        assert resume.status_code == 200, resume.text
        assert resume.json()["computer"]["status"] == "running"

        destroy = await client.post(f"{base}/destroy")
        assert destroy.status_code == 200, destroy.text
        assert destroy.json()["computer"]["status"] == "destroyed"
        state = await client.get(base)
        assert state.status_code == 200, state.text
        assert state.json()["computer"]["status"] == "destroyed"
        assert state.json()["files"] == []

        blocked = await client.post(
            f"{base}/exec",
            json={"argv": ["pwd"], "timeout_seconds": 1},
        )
        assert blocked.status_code == 409



async def test_bot_computer_reports_413_when_existing_workspace_exceeds_quota(tmp_path, monkeypatch):
    driver = BubblewrapDriver(tmp_path / "workspaces")
    runtime = BotComputerRuntime(event_callback=bot_computers._status_event)
    runtime.workspace_root = driver.root
    monkeypatch.setattr(runtime, "_choose_driver", lambda: driver)
    monkeypatch.setattr(bot_computers, "_RUNTIME", runtime)

    async with running_app(tmp_path / "quota.db") as client:
        case = await client.post("/api/cases", json={"title": "Quota"})
        base = f"/api/cases/{case.json()['id']}/bots/research/computer"
        started = await client.post(f"{base}/start")
        assert started.status_code == 200, started.text
        written = await client.post(f"{base}/files", json={"path": "a.txt", "content": "12345"})
        assert written.status_code == 200, written.text

        monkeypatch.setattr(bot_computer_runtime, "MAX_WORKSPACE_BYTES", 4)
        rejected = await client.post(f"{base}/files", json={"path": "b.txt", "content": "x"})
        assert rejected.status_code == 413, rejected.text
        assert (await client.get(f"{base}/files/a.txt")).json()["file"]["content"] == "12345"
