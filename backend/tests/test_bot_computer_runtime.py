"""Unit and real-runtime checks for isolated per-case/per-Bot workspaces."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from sqlmodel import Session, create_engine

from app.services import bot_computer_runtime as computer_runtime_service
from app.models_computers import BotComputer
from app.services.bot_computer_runtime import (
    BubblewrapDriver,
    BotComputerRuntime,
    ComputerConflict,
    ComputerRuntimeError,
    ComputerUnavailable,
    DockerDriver,
    identity_digest,
    normalize_relative_path,
    validate_argv,
)


@pytest.fixture
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'computers.db'}", connect_args={"check_same_thread": False})
    BotComputer.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _forced_bwrap_runtime(tmp_path: Path, monkeypatch) -> tuple[BotComputerRuntime, BubblewrapDriver]:
    runtime = BotComputerRuntime()
    driver = BubblewrapDriver(tmp_path / "isolated-workspaces")
    runtime.workspace_root = driver.root
    monkeypatch.setattr(runtime, "_choose_driver", lambda: driver)
    return runtime, driver


def test_case_bot_identity_and_argv_path_guards():
    assert identity_digest("case-1", "research") == identity_digest("case-1", "research")
    assert identity_digest("case-1", "research") != identity_digest("case-2", "research")
    assert identity_digest("case-1", "research") != identity_digest("case-1", "review")
    assert validate_argv(["ls", "-la", "notes"]) == ["ls", "-la", "notes"]
    for argv in (
        ["sh", "-c", "pwd"],
        ["python3", "-c", "print(1)"],
        ["cat", "../secrets"],
        ["cat", "/etc/passwd"],
        ["ls;id"],
    ):
        with pytest.raises(ComputerRuntimeError):
            validate_argv(argv)
    for path in ("../outside", "/etc/passwd", "~/secret", "a/../../b"):
        with pytest.raises(ComputerRuntimeError):
            normalize_relative_path(path)
    assert normalize_relative_path("", allow_empty=True) == ""


def test_docker_driver_accepts_scoped_remote_rootless_host_and_rejects_credentials():
    remote = DockerDriver(host="ssh://sandbox@bots.example.net:2222")
    remote.binary = "/mock/docker"
    assert remote.is_remote_host is True
    assert remote._argv("info")[-2:] == ["--host=ssh://sandbox@bots.example.net:2222", "info"]
    with pytest.raises(ComputerUnavailable):
        DockerDriver(host="ssh://sandbox:password@bots.example.net")
    with pytest.raises(ComputerUnavailable):
        DockerDriver(host="tcp://0.0.0.0:2375")


def test_bwrap_runtime_isolated_workspace_and_tool_gate(db_session, tmp_path, monkeypatch):
    if not Path("/usr/bin/bwrap").exists() and not Path("/bin/bwrap").exists():
        pytest.fail("bwrap is required for the local fallback test")
    runtime, driver = _forced_bwrap_runtime(tmp_path, monkeypatch)
    first = runtime.start(db_session, "case-a", "research")
    second = runtime.start(db_session, "case-b", "research")
    assert first.driver == "bwrap"
    assert first.runtime_mode == "isolated-per-command"
    assert first.status == second.status == "running"
    assert first.workspace_initialized and second.workspace_initialized
    assert driver.workspace_path(first) != driver.workspace_path(second)

    runtime.write_file(db_session, "case-a", "research", "reports/summary.txt", "only case A")
    assert runtime.read_file(db_session, "case-a", "research", "reports/summary.txt")["content"] == "only case A"
    assert runtime.list_files(db_session, "case-b", "research") == []
    with pytest.raises(ComputerRuntimeError):
        runtime.read_file(db_session, "case-a", "research", "../outside")

    outside = tmp_path / "host-secret.txt"
    outside.write_text("must not be readable", encoding="utf-8")
    (driver.workspace_path(first) / "escape").symlink_to(outside)
    with pytest.raises(ComputerRuntimeError):
        runtime.read_file(db_session, "case-a", "research", "escape")

    with pytest.raises(ComputerConflict):
        runtime.exec_for_bot(db_session, "case-a", "research", ["pwd"])
    runtime.set_tools_enabled(db_session, "case-a", "research", True)
    result = runtime.exec_for_bot(db_session, "case-a", "research", ["pwd"])
    assert result.exit_code == 0 and result.stdout.strip() == "/workspace"
    assert runtime.status(db_session, "case-a", "research")["tools_enabled"] is True

    runtime.pause(db_session, "case-a", "research")
    assert runtime.status(db_session, "case-a", "research")["status"] == "paused"
    with pytest.raises(ComputerConflict):
        runtime.exec(db_session, "case-a", "research", ["pwd"])
    runtime.resume(db_session, "case-a", "research")
    assert runtime.exec(db_session, "case-a", "research", ["pwd"]).exit_code == 0
    runtime.destroy(db_session, "case-a", "research")
    runtime.destroy(db_session, "case-b", "research")
    assert runtime.status(db_session, "case-a", "research")["status"] == "destroyed"


def test_bwrap_command_output_stream_timeout_and_pause_gate(db_session, tmp_path, monkeypatch):
    runtime, driver = _forced_bwrap_runtime(tmp_path, monkeypatch)
    runtime.start(db_session, "case-stream", "evidence")
    runtime.write_file(
        db_session,
        "case-stream",
        "evidence",
        "emit.py",
        "import time\nprint('early', flush=True)\ntime.sleep(0.6)\nprint('late', flush=True)\n",
    )
    chunks: list[tuple[str, bytes]] = []
    first_chunk = threading.Event()
    result_box = []

    def collect(stream: str, chunk: bytes) -> None:
        chunks.append((stream, chunk))
        first_chunk.set()

    def run_command() -> None:
        result_box.append(
            runtime.exec(
                db_session,
                "case-stream",
                "evidence",
                ["python3", "emit.py"],
                timeout_seconds=3,
                output_callback=collect,
            )
        )

    worker = threading.Thread(target=run_command)
    worker.start()
    assert first_chunk.wait(2), "stdout should be delivered before the command finishes"
    assert worker.is_alive(), "first output must arrive while the process is still running"
    runtime.pause(db_session, "case-stream", "evidence")
    time.sleep(0.15)
    assert worker.is_alive(), "pause must suspend an active bwrap process"
    runtime.resume(db_session, "case-stream", "evidence")
    worker.join(4)
    assert not worker.is_alive()
    assert result_box[0].exit_code == 0
    assert b"early" in b"".join(chunk for _, chunk in chunks)
    assert b"late" in b"".join(chunk for _, chunk in chunks)

    runtime.write_file(
        db_session,
        "case-stream",
        "evidence",
        "sleep.py",
        "import time\ntime.sleep(5)\n",
    )
    timed = runtime.exec(db_session, "case-stream", "evidence", ["python3", "sleep.py"], timeout_seconds=1)
    assert timed.timed_out and timed.exit_code == 124
    runtime.destroy(db_session, "case-stream", "evidence")


def test_bwrap_workspace_total_quota_includes_command_output_and_preserves_last_snapshot(
    db_session, tmp_path, monkeypatch
):
    runtime, driver = _forced_bwrap_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(computer_runtime_service, "MAX_WORKSPACE_BYTES", 16 * 1024)
    runtime.start(db_session, "case-quota", "research")
    runtime.write_file(
        db_session,
        "case-quota",
        "research",
        "baseline.py",
        "import os\nopen('baseline.dat', 'wb').close()\nos.truncate('baseline.dat', 10000)\n",
    )
    baseline = runtime.exec(db_session, "case-quota", "research", ["python3", "baseline.py"], 5)
    assert baseline.exit_code == 0
    assert driver.workspace_path(runtime.get_row(db_session, "case-quota", "research")).joinpath("baseline.dat").stat().st_size == 10000

    runtime.write_file(
        db_session,
        "case-quota",
        "research",
        "overflow.py",
        "import os\nopen('overflow.dat', 'wb').close()\nos.truncate('overflow.dat', 10000)\n",
    )
    overflow = runtime.exec(db_session, "case-quota", "research", ["python3", "overflow.py"], 5)
    assert overflow.quota_exceeded is True
    assert overflow.exit_code == 122
    workspace = driver.workspace_path(runtime.get_row(db_session, "case-quota", "research"))
    assert not (workspace / "overflow.dat").exists()
    assert sum(path.stat().st_size for path in workspace.rglob("*") if path.is_file() and not path.is_symlink()) <= 16 * 1024
    runtime.destroy(db_session, "case-quota", "research")


def test_docker_rootless_integration_real_container(db_session, tmp_path, monkeypatch):
    # This lifecycle test exercises the small legacy command image and does
    # not pull the much larger graphical CUA image in a test environment.
    driver = DockerDriver(image="python:3.12-alpine")
    available, reason = driver.availability()
    if not available:
        pytest.skip(f"rootless Docker integration unavailable: {reason}")

    runtime = BotComputerRuntime()
    monkeypatch.setattr(runtime, "_choose_driver", lambda: driver)
    monkeypatch.setattr(runtime, "_driver_for", lambda row: driver)
    row_a = runtime.start(db_session, "docker-case-a", "research")
    row_b = None
    try:
        assert row_a.driver == "docker"
        assert row_a.runtime_mode == "persistent-container"
        assert row_a.container_name and row_a.volume_name
        runtime.write_file(db_session, "docker-case-a", "research", "script.py", "print('container-ok')\n")
        result = runtime.exec(db_session, "docker-case-a", "research", ["python3", "script.py"], 10)
        assert result.exit_code == 0
        assert "container-ok" in result.stdout
        assert runtime.read_file(db_session, "docker-case-a", "research", "script.py")["content"].startswith("print")

        large_text = "授权文件传输测试\n" * 30_000
        runtime.write_file(db_session, "docker-case-a", "research", "large.txt", large_text)
        assert runtime.read_file(db_session, "docker-case-a", "research", "large.txt")["content"] == large_text
        binary_file = bytes(range(256)) * (10 * 1024 * 1024 // 256)
        runtime.write_file_bytes(db_session, "docker-case-a", "research", "attachments/scan.bin", binary_file)
        assert runtime.read_file_bytes(db_session, "docker-case-a", "research", "attachments/scan.bin") == binary_file
        runtime.delete_file(db_session, "docker-case-a", "research", "attachments")
        runtime.delete_file(db_session, "docker-case-a", "research", "large.txt")

        runtime.pause(db_session, "docker-case-a", "research")
        with pytest.raises(ComputerConflict):
            runtime.exec(db_session, "docker-case-a", "research", ["pwd"], 5)
        runtime.resume(db_session, "docker-case-a", "research")
        assert runtime.exec(db_session, "docker-case-a", "research", ["pwd"], 5).exit_code == 0

        monkeypatch.setattr(computer_runtime_service, "MAX_WORKSPACE_BYTES", 16 * 1024)
        runtime.write_file(
            db_session,
            "docker-case-a",
            "research",
            "overflow.py",
            "import os\nopen('overflow.dat', 'wb').close()\nos.truncate('overflow.dat', 20000)\n",
        )
        overflow = runtime.exec(
            db_session,
            "docker-case-a",
            "research",
            ["python3", "overflow.py"],
            5,
        )
        assert overflow.quota_exceeded is True
        assert overflow.exit_code == 122
        runtime.delete_file(db_session, "docker-case-a", "research", "overflow.dat")

        row_b = runtime.start(db_session, "docker-case-b", "research")
        assert row_a.volume_name != row_b.volume_name
        assert runtime.list_files(db_session, "docker-case-b", "research") == []
    finally:
        try:
            runtime.destroy(db_session, "docker-case-a", "research")
        finally:
            if row_b is not None:
                runtime.destroy(db_session, "docker-case-b", "research")

