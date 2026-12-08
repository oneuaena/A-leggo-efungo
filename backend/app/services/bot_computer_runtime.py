"""Isolated per-case, per-Bot execution workspaces.

The Docker driver uses only an explicitly selected rootless daemon and never
bind-mounts host directories. The local fallback uses bubblewrap user, mount,
PID, IPC, UTS, and network namespaces and exposes only its dedicated workspace
for writes. If neither isolation boundary can be established, operations fail
closed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from uuid import uuid4

from sqlmodel import Session, select

from app.clock import now_iso
from app.config import BACKEND_ROOT
from app.models_computers import BotComputer


MAX_TIMEOUT_SECONDS = 120
DEFAULT_TIMEOUT_SECONDS = 30
MAX_ARG_COUNT = 32
MAX_ARG_BYTES = 4096
MAX_ARGV_BYTES = 8192
MAX_OUTPUT_BYTES_PER_STREAM = 32 * 1024
MAX_PROCESS_OUTPUT_LIMIT = 4 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_WORKSPACE_BYTES = 256 * 1024 * 1024
MAX_WORKSPACE_ENTRIES = 10_000
MAX_LIST_ENTRIES = 500
DEFAULT_IMAGE = "python:3.12-alpine"
ALLOWED_EXECUTABLES = frozenset(
    {"pwd", "ls", "cat", "head", "tail", "wc", "mkdir", "touch", "cp", "mv", "rm", "python", "python3"}
)
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,200}$")
_SCOPE_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_SCOPE_LOCKS_GUARD = threading.Lock()
_COMMAND_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_ACTIVE_LOCAL_PROCESSES: dict[tuple[str, str], subprocess.Popen] = {}
_LOCAL_PAUSED_SCOPES: set[tuple[str, str]] = set()
_LOCAL_PROCESS_GUARD = threading.RLock()


class ComputerRuntimeError(RuntimeError):
    """A safe, user-facing runtime failure with an HTTP status code."""

    def __init__(self, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


class ComputerUnavailable(ComputerRuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 503)


class ComputerNotFound(ComputerRuntimeError):
    def __init__(self, message: str = "Bot 电脑不存在") -> None:
        super().__init__(message, 404)


class ComputerConflict(ComputerRuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 409)


@dataclass(frozen=True)
class ProcessResult:
    argv: list[str]
    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    duration_ms: int
    output_truncated: bool = False
    quota_exceeded: bool = False


@dataclass(frozen=True)
class _Capture:
    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    duration_ms: int


def identity_digest(case_id: str, bot_slug: str) -> str:
    """Stable opaque directory/resource prefix for the case+Bot pair."""
    if not case_id or "\x00" in case_id:
        raise ValueError("invalid case identity")
    if not _SLUG_RE.fullmatch(bot_slug or ""):
        raise ValueError("invalid Bot slug")
    return hashlib.sha256(f"{case_id}\x00{bot_slug}".encode("utf-8")).hexdigest()


def validate_argv(argv: list[str]) -> list[str]:
    """Validate an argv vector; shell strings and shell launchers are rejected."""
    if not isinstance(argv, list) or not argv or len(argv) > MAX_ARG_COUNT:
        raise ComputerRuntimeError("命令必须是 1–32 个参数组成的 argv 数组", 400)
    if any(not isinstance(part, str) for part in argv):
        raise ComputerRuntimeError("每个命令参数必须是文本", 400)
    encoded_total = 0
    normalized: list[str] = []
    for index, part in enumerate(argv):
        if not part or "\x00" in part or len(part.encode("utf-8")) > MAX_ARG_BYTES:
            raise ComputerRuntimeError("命令参数为空、过长或包含非法字符", 400)
        encoded_total += len(part.encode("utf-8"))
        if encoded_total > MAX_ARGV_BYTES:
            raise ComputerRuntimeError("命令参数总长度超出限制", 400)
        if index == 0:
            executable = PurePosixPath(part).name
            if part != executable or executable not in ALLOWED_EXECUTABLES:
                raise ComputerRuntimeError("该命令不在 Bot 电脑执行白名单中", 400)
            normalized.append(executable)
            continue
        if part in {"-c", "-m"} or part.startswith("-c=") or part.startswith("-m="):
            raise ComputerRuntimeError("Python 只允许运行工作区内的脚本，不允许内联代码或模块执行", 400)
        # Reject absolute and parent-relative paths, including common --key=/path
        # forms. Command options without a path remain available to the allowlist.
        pathish = part.partition("=")[2] if part.startswith("-") and "=" in part else part
        if pathish.startswith(("/", "~")):
            raise ComputerRuntimeError("命令路径必须位于 Bot 工作区内", 400)
        if ".." in PurePosixPath(pathish).parts:
            raise ComputerRuntimeError("不允许通过 .. 访问工作区以外的路径", 400)
        normalized.append(part)
    return normalized


def normalize_relative_path(value: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or "\x00" in value or len(value) > 512:
        raise ComputerRuntimeError("文件路径无效", 400)
    if value == "" and allow_empty:
        return ""
    path = PurePosixPath(value)
    if path.is_absolute() or value.startswith(("~", "/")):
        raise ComputerRuntimeError("文件路径必须相对 Bot 工作区", 400)
    parts = path.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ComputerRuntimeError("文件路径无效或越过 Bot 工作区边界", 400)
    if any(any(ord(char) < 32 for char in part) for part in parts):
        raise ComputerRuntimeError("文件路径包含控制字符", 400)
    return "/".join(parts)


def _bounded_capture(
    argv: list[str],
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    env: dict[str, str] | None = None,
    on_output: Callable[[str, bytes], None] | None = None,
    scope_key: tuple[str, str] | None = None,
    pass_fds: tuple[int, ...] = (),
) -> _Capture:
    """Run argv without a shell and drain both pipes while bounding retained output."""
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            shell=False,
            start_new_session=True,
            **({"pass_fds": pass_fds} if pass_fds else {}),
        )
    except FileNotFoundError as exc:
        return _Capture(127, False, "", str(exc), False, False, int((time.monotonic() - started) * 1000))
    except OSError as exc:
        return _Capture(126, False, "", str(exc), False, False, int((time.monotonic() - started) * 1000))

    if scope_key is not None:
        with _LOCAL_PROCESS_GUARD:
            _ACTIVE_LOCAL_PROCESSES[scope_key] = process
            if scope_key in _LOCAL_PAUSED_SCOPES:
                try:
                    os.killpg(process.pid, signal.SIGSTOP)
                except ProcessLookupError:
                    pass

    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    guard = threading.Lock()

    def drain(pipe, key: str) -> None:
        try:
            while True:
                chunk = os.read(pipe.fileno(), 4096)
                if not chunk:
                    return
                with guard:
                    available = max_output_bytes - len(buffers[key])
                    if available > 0:
                        buffers[key].extend(chunk[:available])
                    if len(chunk) > max(available, 0):
                        truncated[key] = True
                if on_output is not None:
                    try:
                        on_output(key, chunk)
                    except Exception:
                        # Keep draining so a persistence callback cannot block a pipe.
                        pass
        finally:
            pipe.close()

    stdout_thread = threading.Thread(target=drain, args=(process.stdout, "stdout"), daemon=True)
    stderr_thread = threading.Thread(target=drain, args=(process.stderr, "stderr"), daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    timed_out = False
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    stdout_thread.join(timeout=2)
    stderr_thread.join(timeout=2)
    if process.poll() is None:
        process.kill()
        process.wait()
    elapsed = int((time.monotonic() - started) * 1000)
    if scope_key is not None:
        with _LOCAL_PROCESS_GUARD:
            if _ACTIVE_LOCAL_PROCESSES.get(scope_key) is process:
                _ACTIVE_LOCAL_PROCESSES.pop(scope_key, None)
    return _Capture(
        124 if timed_out else int(process.returncode if process.returncode is not None else -1),
        timed_out,
        bytes(buffers["stdout"]).decode("utf-8", errors="replace"),
        bytes(buffers["stderr"]).decode("utf-8", errors="replace"),
        truncated["stdout"],
        truncated["stderr"],
        elapsed,
    )


def _docker_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        env.pop(key, None)
    return env


class DockerDriver:
    name = "docker"
    runtime_mode = "persistent-container"

    def __init__(self, host: str | None = None, image: str | None = None) -> None:
        self.host = host or os.environ.get("BOT_COMPUTER_DOCKER_HOST", "unix:///var/run/docker.sock")
        self.image = image or os.environ.get("BOT_COMPUTER_IMAGE", DEFAULT_IMAGE)
        if not self.host.startswith("unix://"):
            raise ComputerUnavailable("Bot 电脑只接受本机 Unix socket 上的 rootless Docker daemon")
        if not _IMAGE_RE.fullmatch(self.image) or ".." in self.image:
            raise ComputerUnavailable("BOT_COMPUTER_IMAGE 格式无效")
        self.binary = shutil.which("docker")

    def _argv(self, *args: str) -> list[str]:
        if not self.binary:
            raise ComputerUnavailable("Docker CLI 未安装")
        return [self.binary, f"--host={self.host}", *args]

    def _run(
        self,
        *args: str,
        timeout_seconds: float = 15,
        output_limit: int = 8192,
        on_output: Callable[[str, bytes], None] | None = None,
    ) -> _Capture:
        return _bounded_capture(
            self._argv(*args),
            timeout_seconds=timeout_seconds,
            max_output_bytes=output_limit,
            env=_docker_env(),
            on_output=on_output,
        )

    def availability(self) -> tuple[bool, str]:
        if not self.binary:
            return False, "Docker CLI 未安装"
        response = self._run("info", "--format", "{{json .SecurityOptions}}", timeout_seconds=4)
        if response.timed_out or response.exit_code != 0:
            return False, "rootless Docker daemon 不可访问"
        try:
            options = json.loads(response.stdout)
        except (TypeError, json.JSONDecodeError):
            return False, "无法核验 Docker daemon 隔离模式"
        if not any("name=rootless" in str(option).lower() for option in options or []):
            return False, "Docker daemon 未声明 rootless 模式"
        return True, "rootless Docker 可用"

    def _command(self, *args: str, timeout_seconds: float = 15, output_limit: int = 8192) -> str:
        result = self._run(*args, timeout_seconds=timeout_seconds, output_limit=output_limit)
        if result.timed_out:
            raise ComputerUnavailable("Docker 操作超时")
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()[:600]
            raise ComputerRuntimeError(f"Docker 操作失败：{detail or '未知错误'}", 503)
        return result.stdout.strip()

    def _image_ready(self) -> None:
        check = self._run("image", "inspect", self.image, "--format", "{{.Id}}", timeout_seconds=10)
        if check.exit_code == 0 and check.stdout.strip():
            return
        self._command("pull", self.image, timeout_seconds=300, output_limit=16 * 1024)
        verified = self._run("image", "inspect", self.image, "--format", "{{.Id}}", timeout_seconds=10)
        if verified.exit_code != 0 or not verified.stdout.strip():
            raise ComputerUnavailable("Bot 电脑镜像拉取后仍无法核验")

    def _state(self, row: BotComputer) -> str:
        if not row.container_name:
            return "missing"
        response = self._run(
            "container", "inspect", row.container_name, "--format", "{{json .State}}", timeout_seconds=8
        )
        if response.exit_code != 0:
            return "missing"
        try:
            state = json.loads(response.stdout)
        except (TypeError, json.JSONDecodeError):
            return "unknown"
        if state.get("Paused"):
            return "paused"
        if state.get("Running"):
            return "running"
        if state.get("Status") == "created":
            return "stopped"
        if state.get("Status") in {"exited", "dead", "removing"}:
            return "stopped"
        return "unknown"

    def _volume_exists(self, row: BotComputer) -> bool:
        if not row.volume_name:
            return False
        result = self._run("volume", "inspect", row.volume_name, "--format", "{{.Name}}", timeout_seconds=8)
        return result.exit_code == 0 and result.stdout.strip() == row.volume_name

    def start(self, row: BotComputer) -> None:
        available, reason = self.availability()
        if not available:
            raise ComputerUnavailable(reason)
        self._image_ready()
        state = self._state(row)
        if state == "running":
            return
        if state == "paused":
            self._command("unpause", row.container_name or "", timeout_seconds=10)
            return
        if state == "unknown":
            raise ComputerUnavailable("无法核验 Bot 电脑容器状态")
        if state == "missing":
            volume_exists = self._volume_exists(row)
            if row.workspace_initialized and not volume_exists:
                raise ComputerUnavailable("Bot 工作区卷缺失；为避免静默清空数据，未自动重建")
            if not volume_exists:
                self._command(
                    "volume",
                    "create",
                    "--label",
                    "com.aleggo.bot-computer=true",
                    "--label",
                    f"com.aleggo.scope={identity_digest(row.case_id, row.bot_slug)[:24]}",
                    row.volume_name or "",
                )
            if row.status not in {"destroyed", "starting"} and row.container_name:
                # A missing container with a retained volume may be safely
                # recreated without changing the Bot's persisted workspace.
                pass
            self._create_container(row)
        self._command("start", row.container_name or "", timeout_seconds=15)
        if self._state(row) != "running":
            raise ComputerUnavailable("Docker 未能启动 Bot 电脑")

    def _create_container(self, row: BotComputer) -> None:
        if not row.container_name or not row.volume_name:
            raise ComputerUnavailable("Bot 电脑资源名称未初始化")
        self._image_ready()
        labels = [
            "--label",
            "com.aleggo.bot-computer=true",
            "--label",
            f"com.aleggo.scope={identity_digest(row.case_id, row.bot_slug)[:24]}",
        ]
        args = [
            "container",
            "create",
            "--name",
            row.container_name,
            *labels,
            "--network",
            "none",
            "--hostname",
            "bot-workspace",
            "--user",
            "0:0",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            "64",
            "--memory",
            "536870912",
            "--memory-swap",
            "536870912",
            "--cpus",
            "0.5",
            "--shm-size",
            "16m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=16777216",
            "--mount",
            f"type=volume,src={row.volume_name},dst=/workspace",
            "--workdir",
            "/workspace",
            "--env",
            "HOME=/workspace",
            "--env",
            "TMPDIR=/tmp",
            "--entrypoint",
            "python3",
            row.image or self.image,
            "-c",
            "import time; time.sleep(2147483647)",
        ]
        self._command(*args, timeout_seconds=30)

    def pause(self, row: BotComputer) -> None:
        state = self._state(row)
        if state == "paused":
            return
        if state != "running":
            raise ComputerConflict("Bot 电脑当前未运行")
        try:
            self._command("pause", row.container_name or "", timeout_seconds=10)
        except ComputerRuntimeError as pause_error:
            # Some rootless hosts (including hosts without cgroup freezer) do
            # not support Docker's pause API. Stop the idle workspace container
            # instead; its case+Bot volume remains mounted for resume. If stop
            # also fails, retain the original pause error and do not report a
            # false paused state to the caller.
            try:
                self._command("stop", "--time", "1", row.container_name or "", timeout_seconds=10)
            except ComputerRuntimeError:
                raise pause_error

    def resume(self, row: BotComputer) -> None:
        state = self._state(row)
        if state == "running":
            return
        if state == "stopped":
            self._command("start", row.container_name or "", timeout_seconds=15)
            if self._state(row) != "running":
                raise ComputerUnavailable("Docker 未能恢复 Bot 电脑")
            return
        if state != "paused":
            raise ComputerConflict("Bot 电脑当前未暂停")
        self._command("unpause", row.container_name or "", timeout_seconds=10)

    def destroy(self, row: BotComputer) -> None:
        if row.container_name:
            inspect = self._run("container", "inspect", row.container_name, timeout_seconds=8)
            if inspect.exit_code == 0:
                self._command("container", "rm", "--force", row.container_name, timeout_seconds=20)
        if row.volume_name:
            inspect = self._run("volume", "inspect", row.volume_name, timeout_seconds=8)
            if inspect.exit_code == 0:
                self._command("volume", "rm", "--force", row.volume_name, timeout_seconds=20)

    def exec(
        self,
        row: BotComputer,
        argv: list[str],
        timeout_seconds: int,
        output_callback: Callable[[str, bytes], None] | None = None,
    ) -> ProcessResult:
        if self._state(row) != "running":
            raise ComputerConflict("Bot 电脑必须处于运行状态才能执行命令")
        payload = json.dumps(
            {
                "argv": argv,
                "timeout_seconds": timeout_seconds,
                "output_bytes": MAX_OUTPUT_BYTES_PER_STREAM,
                "workspace_bytes": MAX_WORKSPACE_BYTES,
                "workspace_entries": MAX_WORKSPACE_ENTRIES,
            },
            separators=(",", ":"),
        )
        parser_lock = threading.Lock()
        pending = bytearray()
        output_buffers = {"stdout": bytearray(), "stderr": bytearray()}
        runner_result: dict[str, Any] = {}

        def consume_protocol(stream_name: str, chunk: bytes) -> None:
            if stream_name != "stdout":
                return
            with parser_lock:
                pending.extend(chunk)
                while b"\n" in pending:
                    raw_line, _, rest = pending.partition(b"\n")
                    pending[:] = rest
                    try:
                        event = json.loads(raw_line.decode("utf-8"))
                        if event.get("protocol") != 1:
                            continue
                        if event.get("type") == "chunk" and event.get("stream") in output_buffers:
                            stream = event["stream"]
                            output = base64.b64decode(event.get("data", ""), validate=True)
                            buffer = output_buffers[stream]
                            available = MAX_OUTPUT_BYTES_PER_STREAM - len(buffer)
                            if available > 0:
                                buffer.extend(output[:available])
                            if output_callback is not None:
                                output_callback(stream, output)
                        elif event.get("type") == "done":
                            runner_result.update(event)
                    except (UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError):
                        continue

        capture = self._run(
            "exec",
            "--workdir",
            "/workspace",
            "--env",
            "HOME=/workspace",
            "--env",
            "TMPDIR=/tmp",
            row.container_name or "",
            "python3",
            "-c",
            _COMMAND_RUNNER,
            payload,
            timeout_seconds=timeout_seconds + 15,
            output_limit=(MAX_OUTPUT_BYTES_PER_STREAM * 4) + 8192,
            on_output=consume_protocol,
        )
        if capture.timed_out:
            raise ComputerUnavailable("Docker 命令监管器超时，无法确认 Bot 命令已停止")
        if capture.exit_code != 0:
            detail = (capture.stderr or capture.stdout).strip()[:600]
            raise ComputerUnavailable(f"Docker 命令监管器失败：{detail or '状态未知'}")
        if pending:
            consume_protocol("stdout", b"\n")
        if capture.stdout_truncated or not runner_result:
            detail = (capture.stderr or "").strip()[:300]
            raise ComputerUnavailable("Docker 未返回完整的实时命令结果" + (f"：{detail}" if detail else ""))
        quota_exceeded = bool(runner_result.get("quota_exceeded"))
        stderr = bytes(output_buffers["stderr"]).decode("utf-8", errors="replace")
        if quota_exceeded:
            stderr = (stderr + "\nBot 工作区容量或文件数达到上限；命令已停止，请检查并删除超限文件后继续。\n").strip()
        return ProcessResult(
            argv=argv,
            exit_code=122 if quota_exceeded else int(runner_result.get("exit_code", -1)),
            timed_out=bool(runner_result.get("timed_out", False)),
            stdout=bytes(output_buffers["stdout"]).decode("utf-8", errors="replace"),
            stderr=stderr,
            duration_ms=int(runner_result.get("duration_ms", capture.duration_ms)),
            output_truncated=bool(runner_result.get("output_truncated", False)),
            quota_exceeded=quota_exceeded,
        )

    def _file_action(self, row: BotComputer, payload: dict[str, Any]) -> dict[str, Any]:
        if self._state(row) != "running":
            raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        capture = self._run(
            "exec",
            "--workdir",
            "/workspace",
            row.container_name or "",
            "python3",
            "-c",
            _FILE_HELPER,
            encoded,
            timeout_seconds=20,
            output_limit=(MAX_FILE_BYTES * 2) + 64 * 1024,
        )
        if capture.timed_out or capture.exit_code not in {0, 2}:
            raise ComputerUnavailable("Bot 工作区文件操作未能完成")
        try:
            response = json.loads(capture.stdout)
        except json.JSONDecodeError as exc:
            raise ComputerUnavailable("Bot 工作区未返回可核验的文件结果") from exc
        if not response.get("ok"):
            message = str(response.get("error") or "文件操作失败")[:300]
            raise ComputerRuntimeError(message, 400)
        return response.get("result", {})

    def list_files(self, row: BotComputer, relative_path: str) -> list[dict[str, Any]]:
        return self._file_action(row, {"op": "list", "path": relative_path}).get("entries", [])

    def read_file(self, row: BotComputer, relative_path: str) -> dict[str, Any]:
        return self._file_action(row, {"op": "read", "path": relative_path}).get("file", {})

    def write_file(self, row: BotComputer, relative_path: str, content: str) -> dict[str, Any]:
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ComputerRuntimeError("单个文件最大为 1 MiB", 413)
        payload = {
            "op": "write",
            "path": relative_path,
            "content_b64": base64.b64encode(data).decode("ascii"),
        }
        return self._file_action(row, payload).get("file", {})

    def delete_file(self, row: BotComputer, relative_path: str) -> None:
        self._file_action(row, {"op": "delete", "path": relative_path})


class BubblewrapDriver:
    """Local strict fallback: persistent private files, one isolated process per call."""

    name = "bwrap"
    runtime_mode = "isolated-per-command"

    def __init__(self, root: Path | None = None) -> None:
        self.binary = shutil.which("bwrap")
        self.root = Path(root or os.environ.get("BOT_COMPUTER_WORKSPACE_ROOT", BACKEND_ROOT / "data" / "bot_computers"))

    def workspace_path(self, row: BotComputer) -> Path:
        return self.root / identity_digest(row.case_id, row.bot_slug) / f"g{row.generation}"

    def _prepare_root(self) -> Path:
        root = self.root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if root.is_symlink() or not root.is_dir():
            raise ComputerUnavailable("本机 Bot 工作区根目录必须是实际目录")
        os.chmod(root, 0o700)
        return root.resolve(strict=True)

    def _prepare_workspace(self, row: BotComputer) -> Path:
        root = self._prepare_root()
        digest_dir = root / identity_digest(row.case_id, row.bot_slug)
        digest_dir.mkdir(mode=0o700, exist_ok=True)
        if digest_dir.is_symlink() or digest_dir.resolve(strict=True).parent != root:
            raise ComputerUnavailable("本机 Bot 工作区身份目录越界")
        workspace = digest_dir / f"g{row.generation}"
        workspace.mkdir(mode=0o700, exist_ok=True)
        if workspace.is_symlink() or workspace.resolve(strict=True).parent != digest_dir.resolve(strict=True):
            raise ComputerUnavailable("本机 Bot 工作区目录越界")
        os.chmod(workspace, 0o700)
        return workspace.resolve(strict=True)

    def _base(self, workspace: Path) -> list[str]:
        if not self.binary:
            raise ComputerUnavailable("bubblewrap 未安装")
        if not Path("/usr").is_dir():
            raise ComputerUnavailable("本机 bubblewrap 缺少受限运行时目录 /usr")
        args = [
            self.binary,
            "--die-with-parent",
            "--new-session",
            "--unshare-user",
            "--unshare-all",
            "--disable-userns",
            "--clearenv",
            "--ro-bind",
            "/usr",
            "/usr",
            "--symlink",
            "usr/bin",
            "/bin",
        ]
        if Path("/usr/lib").exists():
            args.extend(["--symlink", "usr/lib", "/lib"])
        if Path("/usr/lib64").exists():
            args.extend(["--symlink", "usr/lib64", "/lib64"])
        args.extend(
            [
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--size",
                "16777216",
                "--tmpfs",
                "/tmp",
                "--size",
                "16777216",
                "--tmpfs",
                "/dev/shm",
                "--dir",
                "/persistence",
                "--ro-bind",
                str(workspace),
                "/persistence",
                "--size",
                str(MAX_WORKSPACE_BYTES),
                "--tmpfs",
                "/workspace",
                "--chmod",
                "0700",
                "/workspace",
                "--chdir",
                "/workspace",
                "--setenv",
                "HOME",
                "/workspace",
                "--setenv",
                "TMPDIR",
                "/tmp",
                "--setenv",
                "PATH",
                "/usr/local/bin:/usr/bin:/bin",
                "--setenv",
                "LANG",
                "C.UTF-8",
                "--cap-drop",
                "ALL",
                "--",
            ]
        )
        return args

    def _base_with_config_fd(self, workspace: Path, config_fd: int | None) -> list[str]:
        args = self._base(workspace)
        if config_fd is None:
            return args
        import fcntl
        import stat

        try:
            info = os.fstat(config_fd)
            f_get_seals = getattr(fcntl, "F_GET_SEALS", 1034)
            seals = fcntl.fcntl(config_fd, f_get_seals)
        except (AttributeError, OSError) as exc:
            raise ComputerUnavailable("MCP stdio memfd/seal 功能不可用") from exc
        required_seals = (
            getattr(fcntl, "F_SEAL_SEAL", 0x0001)
            | getattr(fcntl, "F_SEAL_SHRINK", 0x0002)
            | getattr(fcntl, "F_SEAL_GROW", 0x0004)
            | getattr(fcntl, "F_SEAL_WRITE", 0x0008)
        )
        if not stat.S_ISREG(info.st_mode) or info.st_size > 512 * 1024 or seals & required_seals != required_seals:
            raise ComputerUnavailable("MCP stdio 配置 fd 必须是已封印且不超过 512 KiB 的 memfd")
        try:
            os.lseek(config_fd, 0, os.SEEK_SET)
        except OSError as exc:
            raise ComputerUnavailable("MCP stdio memfd 无法定位到开头") from exc
        # Bubblewrap sees only this one inherited sealed fd, exposed read-only.
        return [*args[:-1], "--ro-bind-data", str(config_fd), "/mcp-stdio-config.json", args[-1]]

    def start(self, row: BotComputer) -> None:
        if not self.binary:
            raise ComputerUnavailable("bubblewrap 未安装")
        root = self._prepare_root()
        expected = root / identity_digest(row.case_id, row.bot_slug) / f"g{row.generation}"
        if row.workspace_initialized and (not expected.exists() or expected.is_symlink()):
            raise ComputerUnavailable("本机 Bot 工作区丢失；为避免静默清空数据，未自动重建")
        workspace = self._prepare_workspace(row)
        if row.workspace_initialized:
            return
        probe = self._run(row, ["python3", "-c", "pass"], timeout_seconds=5, workspace=workspace)
        if probe.exit_code != 0 or probe.timed_out:
            detail = (probe.stderr or probe.stdout).strip()[:500]
            raise ComputerUnavailable(
                "bubblewrap 隔离启动失败；不会改为未隔离本机执行" + (f"：{detail}" if detail else "")
            )

    def _state(self, row: BotComputer) -> str:
        del row
        return "running"

    def pause(self, row: BotComputer) -> None:
        scope = (row.case_id, row.bot_slug)
        with _LOCAL_PROCESS_GUARD:
            _LOCAL_PAUSED_SCOPES.add(scope)
            process = _ACTIVE_LOCAL_PROCESSES.get(scope)
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGSTOP)
                except ProcessLookupError:
                    pass

    def resume(self, row: BotComputer) -> None:
        scope = (row.case_id, row.bot_slug)
        with _LOCAL_PROCESS_GUARD:
            _LOCAL_PAUSED_SCOPES.discard(scope)
            process = _ACTIVE_LOCAL_PROCESSES.get(scope)
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGCONT)
                except ProcessLookupError:
                    pass

    def destroy(self, row: BotComputer) -> None:
        scope = (row.case_id, row.bot_slug)
        with _LOCAL_PROCESS_GUARD:
            _LOCAL_PAUSED_SCOPES.discard(scope)
            process = _ACTIVE_LOCAL_PROCESSES.get(scope)
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        root = self._prepare_root()
        workspace = self.workspace_path(row)
        expected_digest = root / identity_digest(row.case_id, row.bot_slug)
        if not workspace.exists() and not workspace.is_symlink():
            return
        if workspace.is_symlink() or expected_digest.is_symlink():
            raise ComputerUnavailable("拒绝删除符号链接指向的 Bot 工作区")
        resolved = workspace.resolve(strict=True)
        if resolved.parent != expected_digest.resolve(strict=True) or resolved.name != f"g{row.generation}":
            raise ComputerUnavailable("拒绝删除边界外的 Bot 工作区")
        shutil.rmtree(resolved)
        try:
            expected_digest.rmdir()
        except OSError:
            pass

    def _run(
        self,
        row: BotComputer,
        argv: list[str],
        *,
        timeout_seconds: int,
        workspace: Path | None = None,
        output_callback: Callable[[str, bytes], None] | None = None,
        output_limit: int = MAX_OUTPUT_BYTES_PER_STREAM,
        config_fd: int | None = None,
    ) -> ProcessResult:
        if output_limit < 1 or output_limit > MAX_PROCESS_OUTPUT_LIMIT:
            raise ComputerRuntimeError("命令输出上限配置无效", 400)
        workspace = workspace or self._prepare_workspace(row)
        host_env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": "/workspace",
            "TMPDIR": "/tmp",
        }
        seed_usage, seed_entries = _workspace_usage(workspace)
        if seed_usage > MAX_WORKSPACE_BYTES or seed_entries > MAX_WORKSPACE_ENTRIES:
            raise ComputerRuntimeError("Bot 工作区已超过容量或文件数上限", 413)
        payload = json.dumps(
            {
                "argv": argv,
                "timeout_seconds": timeout_seconds,
                "output_bytes": output_limit,
                "workspace_bytes": MAX_WORKSPACE_BYTES,
                "workspace_entries": MAX_WORKSPACE_ENTRIES,
                "archive_bytes": MAX_WORKSPACE_BYTES + MAX_WORKSPACE_ENTRIES * 1024,
            },
            separators=(",", ":"),
        )
        parser_lock = threading.Lock()
        pending = bytearray()
        output_buffers = {"stdout": bytearray(), "stderr": bytearray()}
        runner_result: dict[str, Any] = {}
        archive = tempfile.TemporaryFile()
        archive_size = 0

        def consume_protocol(stream_name: str, chunk: bytes) -> None:
            nonlocal archive_size
            if stream_name != "stdout":
                return
            with parser_lock:
                pending.extend(chunk)
                while b"\n" in pending:
                    raw_line, _, rest = pending.partition(b"\n")
                    pending[:] = rest
                    try:
                        event = json.loads(raw_line.decode("utf-8"))
                        if event.get("protocol") != 1:
                            continue
                        if event.get("type") == "chunk" and event.get("stream") in output_buffers:
                            stream = event["stream"]
                            output = base64.b64decode(event.get("data", ""), validate=True)
                            buffer = output_buffers[stream]
                            available = output_limit - len(buffer)
                            if available > 0:
                                buffer.extend(output[:available])
                            if output_callback is not None:
                                output_callback(stream, output)
                        elif event.get("type") == "snapshot_chunk":
                            data = base64.b64decode(event.get("data", ""), validate=True)
                            archive_size += len(data)
                            if archive_size > MAX_WORKSPACE_BYTES + MAX_WORKSPACE_ENTRIES * 1024:
                                runner_result["protocol_error"] = "snapshot_too_large"
                                continue
                            archive.write(data)
                        elif event.get("type") == "done":
                            runner_result.update(event)
                    except (UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError):
                        continue

        capture = _bounded_capture(
            [*self._base_with_config_fd(workspace, config_fd), "python3", "-c", _BWRAP_RUNNER, payload],
            timeout_seconds=timeout_seconds + 15,
            max_output_bytes=16 * 1024,
            env=host_env,
            on_output=consume_protocol,
            scope_key=(row.case_id, row.bot_slug),
            pass_fds=(config_fd,) if config_fd is not None else (),
        )
        if pending:
            consume_protocol("stdout", b"\n")
        try:
            if capture.timed_out or capture.exit_code != 0 or not runner_result:
                detail = (capture.stderr or capture.stdout).strip()[:500]
                raise ComputerUnavailable("bubblewrap 命令监管器未返回完整结果" + (f"：{detail}" if detail else ""))
            quota_exceeded = bool(runner_result.get("quota_exceeded"))
            if not quota_exceeded:
                if runner_result.get("snapshot_error") or runner_result.get("protocol_error"):
                    raise ComputerUnavailable("bubblewrap 工作区快照未能安全同步")
                if archive_size == 0:
                    raise ComputerUnavailable("bubblewrap 未返回工作区快照")
                archive.seek(0)
                self._install_snapshot(workspace, archive)
            exit_code = 122 if quota_exceeded else int(runner_result.get("exit_code", capture.exit_code))
            stderr = bytes(output_buffers["stderr"]).decode("utf-8", errors="replace")
            if quota_exceeded:
                stderr = (stderr + "\nBot 工作区容量或文件数已达到上限；本次文件变更未保存。\n").strip()
            return ProcessResult(
                argv=argv,
                exit_code=exit_code,
                timed_out=bool(runner_result.get("timed_out", False)),
                stdout=bytes(output_buffers["stdout"]).decode("utf-8", errors="replace"),
                stderr=stderr,
                duration_ms=int(runner_result.get("duration_ms", capture.duration_ms)),
                output_truncated=bool(runner_result.get("output_truncated", False)),
                quota_exceeded=quota_exceeded,
            )
        finally:
            archive.close()

    @staticmethod
    def _install_snapshot(workspace: Path, archive) -> None:
        """Safely unpack a bounded workspace snapshot and atomically replace it."""
        parent = workspace.parent.resolve(strict=True)
        stage = Path(tempfile.mkdtemp(prefix=".bot-computer-stage-", dir=parent))
        backup = parent / f".{workspace.name}.{uuid4().hex}.old"
        total = 0
        count = 0
        try:
            with tarfile.open(fileobj=archive, mode="r:") as tar:
                for member in tar:
                    raw_parts = member.name.split("/")
                    if member.name.startswith("/") or any(part in {".", ".."} for part in raw_parts):
                        raise ComputerUnavailable("拒绝同步越过 Bot 工作区边界的路径")
                    parts = [part for part in raw_parts if part]
                    if not parts:
                        continue
                    count += 1
                    if count > MAX_WORKSPACE_ENTRIES:
                        raise ComputerRuntimeError("Bot 工作区文件数已达到上限", 413)
                    target = stage
                    for part in parts[:-1]:
                        target = target / part
                        if target.is_symlink():
                            raise ComputerUnavailable("拒绝穿过工作区快照中的符号链接")
                        target.mkdir(mode=0o700, exist_ok=True)
                    target = target / parts[-1]
                    if member.isdir():
                        if target.is_symlink():
                            raise ComputerUnavailable("工作区快照目录与符号链接冲突")
                        target.mkdir(mode=0o700, exist_ok=True)
                    elif member.issym():
                        if target.exists() or target.is_symlink():
                            raise ComputerUnavailable("工作区快照包含重复路径")
                        os.symlink(member.linkname, target)
                    elif member.isfile():
                        if member.size < 0 or total + member.size > MAX_WORKSPACE_BYTES:
                            raise ComputerRuntimeError("Bot 工作区容量已达到上限", 413)
                        total += member.size
                        source = tar.extractfile(member)
                        if source is None:
                            raise ComputerUnavailable("工作区快照文件数据缺失")
                        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                        fd = os.open(target, flags, 0o600)
                        with os.fdopen(fd, "wb") as stream:
                            shutil.copyfileobj(source, stream, length=64 * 1024)
                    else:
                        raise ComputerUnavailable("工作区快照包含不支持的文件类型")
            stage_bytes, stage_entries = _workspace_usage(stage)
            if stage_bytes > MAX_WORKSPACE_BYTES or stage_entries > MAX_WORKSPACE_ENTRIES:
                raise ComputerRuntimeError("Bot 工作区容量或文件数已达到上限", 413)
            if workspace.is_symlink() or workspace.resolve(strict=True).parent != parent:
                raise ComputerUnavailable("拒绝替换越界的 Bot 工作区")
            os.replace(workspace, backup)
            try:
                os.replace(stage, workspace)
            except Exception:
                os.replace(backup, workspace)
                raise
            shutil.rmtree(backup)
        except Exception:
            if backup.exists() and not workspace.exists():
                os.replace(backup, workspace)
            raise
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def exec(
        self,
        row: BotComputer,
        argv: list[str],
        timeout_seconds: int,
        output_callback: Callable[[str, bytes], None] | None = None,
    ) -> ProcessResult:
        return self._run(
            row,
            argv,
            timeout_seconds=timeout_seconds,
            output_callback=output_callback,
        )

    def _file_root(self, row: BotComputer) -> Path:
        expected = self.workspace_path(row)
        if row.workspace_initialized and (not expected.exists() or expected.is_symlink()):
            raise ComputerUnavailable("Bot 工作区目录丢失")
        workspace = self._prepare_workspace(row)
        if workspace.is_symlink():
            raise ComputerUnavailable("Bot 工作区不可用")
        return workspace

    def list_files(self, row: BotComputer, relative_path: str) -> list[dict[str, Any]]:
        root = self._file_root(row)
        target = _host_safe_path(root, relative_path, allow_root=True)
        if not target.is_dir():
            raise ComputerRuntimeError("目标不是目录", 400)
        entries: list[dict[str, Any]] = []
        for item in sorted(target.iterdir(), key=lambda p: p.name)[:MAX_LIST_ENTRIES]:
            is_link = item.is_symlink()
            entries.append(
                {
                    "name": item.name,
                    "path": item.relative_to(root).as_posix(),
                    "is_dir": item.is_dir() and not is_link,
                    "size_bytes": 0 if is_link or item.is_dir() else item.stat().st_size,
                }
            )
        return entries

    def read_file(self, row: BotComputer, relative_path: str) -> dict[str, Any]:
        root = self._file_root(row)
        target = _host_safe_path(root, relative_path)
        if not target.is_file() or target.is_symlink():
            raise ComputerRuntimeError("文件不存在或不是普通文件", 404)
        data = target.read_bytes()
        if len(data) > MAX_FILE_BYTES:
            raise ComputerRuntimeError("单个文件最大为 1 MiB", 413)
        return _file_response(relative_path, data)

    def write_file(self, row: BotComputer, relative_path: str, content: str) -> dict[str, Any]:
        root = self._file_root(row)
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ComputerRuntimeError("单个文件最大为 1 MiB", 413)
        target = _host_safe_path(root, relative_path)
        missing_directories = 0
        parent = target.parent
        while parent != root and not parent.exists():
            missing_directories += 1
            parent = parent.parent
        old_size = target.stat().st_size if target.exists() else 0
        _check_workspace_size(
            root,
            delta=len(data) - old_size,
            add_entries=missing_directories + (0 if target.exists() else 1),
        )
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = _host_safe_path(root, relative_path)
        if target.exists() and (not target.is_file() or target.is_symlink()):
            raise ComputerRuntimeError("只能覆盖普通文件", 400)
        temp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            with temp.open("xb") as stream:
                stream.write(data)
            os.replace(temp, target)
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
        return _file_response(relative_path, data, include_content=False)

    def delete_file(self, row: BotComputer, relative_path: str) -> None:
        root = self._file_root(row)
        target = _host_safe_path(root, relative_path)
        if not target.exists() and not target.is_symlink():
            raise ComputerNotFound("Bot 工作区文件不存在")
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        else:
            raise ComputerRuntimeError("无法删除此文件类型", 400)


class BotComputerRuntime:
    """Coordinates scoped database rows and isolated execution drivers."""

    def __init__(self, event_callback: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.event_callback = event_callback
        self.workspace_root = Path(
            os.environ.get("BOT_COMPUTER_WORKSPACE_ROOT", BACKEND_ROOT / "data" / "bot_computers")
        )

    def _lock(self, case_id: str, bot_slug: str) -> threading.RLock:
        key = (case_id, bot_slug)
        with _SCOPE_LOCKS_GUARD:
            return _SCOPE_LOCKS.setdefault(key, threading.RLock())

    def _command_lock(self, case_id: str, bot_slug: str) -> threading.Lock:
        key = (case_id, bot_slug)
        with _SCOPE_LOCKS_GUARD:
            return _COMMAND_LOCKS.setdefault(key, threading.Lock())

    def get_row(self, session: Session, case_id: str, bot_slug: str) -> BotComputer | None:
        return session.exec(
            select(BotComputer).where(BotComputer.case_id == case_id, BotComputer.bot_slug == bot_slug)
        ).first()

    def _new_row(self, case_id: str, bot_slug: str) -> BotComputer:
        return BotComputer(
            id=str(uuid4()),
            case_id=case_id,
            bot_slug=bot_slug,
            driver="unselected",
            runtime_mode="unavailable",
            status="stopped",
            generation=1,
            created_at=now_iso(),
            updated_at=now_iso(),
        )

    def _choose_driver(self) -> DockerDriver | BubblewrapDriver:
        docker = DockerDriver()
        available, _reason = docker.availability()
        if available:
            return docker
        fallback = BubblewrapDriver(self.workspace_root)
        if fallback.binary:
            return fallback
        raise ComputerUnavailable("没有可用的 rootless Docker 或 bubblewrap 隔离运行时")

    def _driver_for(self, row: BotComputer) -> DockerDriver | BubblewrapDriver:
        if row.driver == "docker":
            return DockerDriver(image=row.image)
        if row.driver == "bwrap":
            return BubblewrapDriver(self.workspace_root)
        return self._choose_driver()

    def _emit(self, row: BotComputer, action: str, **payload: Any) -> None:
        if self.event_callback is None:
            return
        event = {
            "case_id": row.case_id,
            "bot_slug": row.bot_slug,
            "action": action,
            "status": row.status,
            "driver": row.driver,
            "runtime_mode": row.runtime_mode,
            "generation": row.generation,
            "occurred_at": now_iso(),
            **payload,
        }
        self.event_callback(event)

    def start(self, session: Session, case_id: str, bot_slug: str) -> BotComputer:
        with self._lock(case_id, bot_slug):
            row = self.get_row(session, case_id, bot_slug)
            if row is None:
                row = self._new_row(case_id, bot_slug)
                session.add(row)
            elif row.status == "paused":
                return row
            elif row.status == "destroyed":
                row.generation += 1
                row.status = "stopped"
                row.tools_enabled = False
                row.workspace_initialized = False
                row.container_name = None
                row.volume_name = None
                row.image = None
            driver = self._driver_for(row)
            row.driver = driver.name
            row.runtime_mode = driver.runtime_mode
            if isinstance(driver, DockerDriver):
                digest = identity_digest(case_id, bot_slug)[:24]
                suffix = f"g{row.generation}"
                row.container_name = f"leggo-bot-{digest}-{suffix}"
                row.volume_name = f"leggo-workspace-{digest}-{suffix}"
                row.image = driver.image
            else:
                row.container_name = None
                row.volume_name = None
                row.image = None
            row.status = "starting"
            row.last_error = None
            row.updated_at = now_iso()
            session.add(row)
            session.commit()
            try:
                driver.start(row)
            except ComputerRuntimeError as exc:
                row.status = "failed"
                row.last_error = str(exc)[:600]
                row.updated_at = now_iso()
                session.add(row)
                session.commit()
                self._emit(row, "start_failed", error=row.last_error)
                raise
            row.status = "running"
            row.workspace_initialized = True
            row.last_error = None
            row.updated_at = now_iso()
            session.add(row)
            session.commit()
            session.refresh(row)
            self._emit(row, "started")
            return row

    def _require_row(self, session: Session, case_id: str, bot_slug: str) -> BotComputer:
        row = self.get_row(session, case_id, bot_slug)
        if row is None:
            raise ComputerNotFound()
        return row

    def pause(self, session: Session, case_id: str, bot_slug: str) -> BotComputer:
        with self._lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status == "paused":
                return row
            if row.status != "running":
                raise ComputerConflict("只有运行中的 Bot 电脑可以暂停")
            self._driver_for(row).pause(row)
            row.status = "paused"
            row.updated_at = now_iso()
            session.add(row)
            session.commit()
            session.refresh(row)
            self._emit(row, "paused")
            return row

    def resume(self, session: Session, case_id: str, bot_slug: str) -> BotComputer:
        with self._lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status == "running":
                return row
            if row.status != "paused":
                raise ComputerConflict("只有已暂停的 Bot 电脑可以恢复")
            self._driver_for(row).resume(row)
            row.status = "running"
            row.workspace_initialized = True
            row.updated_at = now_iso()
            session.add(row)
            session.commit()
            session.refresh(row)
            self._emit(row, "resumed")
            return row

    def destroy(self, session: Session, case_id: str, bot_slug: str) -> BotComputer:
        with self._command_lock(case_id, bot_slug):
            with self._lock(case_id, bot_slug):
                row = self._require_row(session, case_id, bot_slug)
                if row.status != "destroyed":
                    try:
                        self._driver_for(row).destroy(row)
                    except ComputerRuntimeError as exc:
                        row.status = "failed"
                        row.last_error = str(exc)[:600]
                        row.updated_at = now_iso()
                        session.add(row)
                        session.commit()
                        self._emit(row, "destroy_failed", error=row.last_error)
                        raise
                    row.status = "destroyed"
                    row.tools_enabled = False
                    row.workspace_initialized = False
                    row.last_error = None
                    row.updated_at = now_iso()
                    session.add(row)
                    session.commit()
                    session.refresh(row)
                    self._emit(row, "destroyed")
                return row

    def status(self, session: Session, case_id: str, bot_slug: str) -> dict[str, Any]:
        row = self.get_row(session, case_id, bot_slug)
        if row is None:
            return self.state_payload(None, case_id, bot_slug)
        if row.driver == "docker" and row.status in {"running", "paused"}:
            try:
                actual = DockerDriver(image=row.image)._state(row)
                if actual in {"running", "paused"} and actual != row.status:
                    row.status = actual
                    row.updated_at = now_iso()
                    session.add(row)
                    session.commit()
            except ComputerRuntimeError as exc:
                row.last_error = str(exc)[:600]
        return self.state_payload(row, case_id, bot_slug)

    def state_payload(
        self, row: BotComputer | None, case_id: str, bot_slug: str
    ) -> dict[str, Any]:
        digest = identity_digest(case_id, bot_slug)
        return {
            "case_id": case_id,
            "bot_slug": bot_slug,
            "status": row.status if row else "stopped",
            "driver": row.driver if row else "unselected",
            "runtime_mode": row.runtime_mode if row else "unavailable",
            "persistent": bool(row and row.driver == "docker"),
            "tools_enabled": bool(row and row.tools_enabled),
            "workspace": {"id": digest[:16], "root": "/workspace"},
            "limits": {
                "command_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
                "command_output_bytes_per_stream": MAX_OUTPUT_BYTES_PER_STREAM,
                "file_bytes_max": MAX_FILE_BYTES,
                "workspace_bytes_max": MAX_WORKSPACE_BYTES,
                "workspace_entries_max": MAX_WORKSPACE_ENTRIES,
                "network": "disabled",
            },
            "last_error": row.last_error if row else None,
            "created_at": row.created_at if row else None,
            "updated_at": row.updated_at if row else None,
        }

    def exec(
        self,
        session: Session,
        case_id: str,
        bot_slug: str,
        argv: list[str],
        timeout_seconds: int | None = None,
        output_callback: Callable[[str, bytes], None] | None = None,
    ) -> ProcessResult:
        validated = validate_argv(argv)
        timeout = _normalize_timeout(timeout_seconds)
        with self._command_lock(case_id, bot_slug):
            with self._lock(case_id, bot_slug):
                row = self._require_row(session, case_id, bot_slug)
                if row.status != "running":
                    raise ComputerConflict("Bot 电脑必须处于运行状态才能执行命令")
                driver = self._driver_for(row)
            result = driver.exec(row, validated, timeout, output_callback=output_callback)
            self._emit(
                row,
                "command_completed",
                executable=validated[0],
                exit_code=result.exit_code,
                timed_out=result.timed_out,
                quota_exceeded=result.quota_exceeded,
                output_truncated=result.output_truncated,
                duration_ms=result.duration_ms,
            )
            return result

    def set_tools_enabled(
        self, session: Session, case_id: str, bot_slug: str, enabled: bool
    ) -> BotComputer:
        if not isinstance(enabled, bool):
            raise ComputerRuntimeError("enabled 必须是布尔值", 400)
        with self._lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if enabled and row.status != "running":
                raise ComputerConflict("只有运行中的 Bot 电脑可以授权 Bot 工具")
            row.tools_enabled = enabled
            row.updated_at = now_iso()
            session.add(row)
            session.commit()
            session.refresh(row)
            self._emit(row, "tools_enabled" if enabled else "tools_disabled")
            return row

    def require_bot_tool_access(self, session: Session, case_id: str, bot_slug: str) -> BotComputer:
        """Gate used by Agent ToolContext integrations, separate from owner UI calls."""
        row = self._require_row(session, case_id, bot_slug)
        if row.status != "running" or not row.tools_enabled:
            raise ComputerConflict("此 Bot 尚未由用户启用运行中的电脑工具")
        return row

    def exec_for_bot(
        self,
        session: Session,
        case_id: str,
        bot_slug: str,
        argv: list[str],
        timeout_seconds: int | None = None,
        output_callback: Callable[[str, bytes], None] | None = None,
    ) -> ProcessResult:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.exec(session, case_id, bot_slug, argv, timeout_seconds, output_callback)

    def list_files_for_bot(self, session: Session, case_id: str, bot_slug: str, path: str = "") -> list[dict[str, Any]]:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.list_files(session, case_id, bot_slug, path)

    def read_file_for_bot(self, session: Session, case_id: str, bot_slug: str, path: str) -> dict[str, Any]:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.read_file(session, case_id, bot_slug, path)

    def write_file_for_bot(
        self, session: Session, case_id: str, bot_slug: str, path: str, content: str
    ) -> dict[str, Any]:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.write_file(session, case_id, bot_slug, path, content)

    def list_files(self, session: Session, case_id: str, bot_slug: str, path: str = "") -> list[dict[str, Any]]:
        relative_path = normalize_relative_path(path, allow_empty=True)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
            return self._driver_for(row).list_files(row, relative_path)

    def read_file(self, session: Session, case_id: str, bot_slug: str, path: str) -> dict[str, Any]:
        relative_path = normalize_relative_path(path)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
            return self._driver_for(row).read_file(row, relative_path)

    def write_file(
        self, session: Session, case_id: str, bot_slug: str, path: str, content: str
    ) -> dict[str, Any]:
        relative_path = normalize_relative_path(path)
        if not isinstance(content, str):
            raise ComputerRuntimeError("文件内容必须是 UTF-8 文本", 400)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
            return self._driver_for(row).write_file(row, relative_path, content)

    def delete_file(self, session: Session, case_id: str, bot_slug: str, path: str) -> None:
        relative_path = normalize_relative_path(path)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
            self._driver_for(row).delete_file(row, relative_path)


def _normalize_timeout(timeout_seconds: int | None) -> int:
    timeout = DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise ComputerRuntimeError(f"timeout_seconds 必须在 1–{MAX_TIMEOUT_SECONDS} 之间", 400)
    return timeout


def _host_safe_path(root: Path, relative_path: str, *, allow_root: bool = False) -> Path:
    normalized = normalize_relative_path(relative_path, allow_empty=allow_root)
    resolved_root = root.resolve(strict=True)
    target = resolved_root.joinpath(*PurePosixPath(normalized).parts) if normalized else resolved_root
    cursor = resolved_root
    for part in PurePosixPath(normalized).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ComputerRuntimeError("Bot 工作区不允许穿过符号链接访问文件", 400)
    resolved = target.resolve(strict=False)
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ComputerRuntimeError("文件路径越过 Bot 工作区边界", 400) from exc
    return target


def _workspace_usage(root: Path) -> tuple[int, int]:
    total = 0
    entries = 0
    for path in root.rglob("*"):
        entries += 1
        if entries > MAX_WORKSPACE_ENTRIES:
            return total, entries
        try:
            if path.is_symlink():
                continue
            if path.is_file():
                total += path.stat().st_size
                if total > MAX_WORKSPACE_BYTES:
                    return total
        except (FileNotFoundError, PermissionError):
            continue
    return total, entries


def _check_workspace_size(root: Path, *, delta: int = 0, add_entries: int = 0) -> None:
    used, entries = _workspace_usage(root)
    if used + max(delta, 0) > MAX_WORKSPACE_BYTES or entries + add_entries > MAX_WORKSPACE_ENTRIES:
        raise ComputerRuntimeError("Bot 工作区容量或文件数已达到上限", 413)


def _file_response(path: str, data: bytes, *, include_content: bool = True) -> dict[str, Any]:
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ComputerRuntimeError("此文件不是 UTF-8 文本，文件 API 不提供二进制内容", 415) from exc
    response = {
        "path": path,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if include_content:
        response["content"] = content
    return response


_BWRAP_RUNNER = r'''import base64, json, os, shutil, signal, stat, subprocess, sys, tarfile, threading, time
payload = json.loads(sys.argv[1])
limit = int(payload["output_bytes"])
workspace_limit = int(payload["workspace_bytes"])
entry_limit = int(payload["workspace_entries"])
archive_limit = int(payload["archive_bytes"])
root = "/workspace"
seed = "/persistence"
started = time.monotonic()
out = bytearray()
err = bytearray()
truncated = [False, False]
guard = threading.Lock()
wire_guard = threading.Lock()
def emit(event):
    with wire_guard:
        sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
        sys.stdout.flush()
def drain(pipe, target, index):
    while True:
        data = os.read(pipe.fileno(), 4096)
        if not data: return
        with guard:
            space = limit - len(target)
            kept = data[:space] if space > 0 else b""
            if kept: target.extend(kept)
            if len(data) > max(space, 0): truncated[index] = True
        if kept:
            emit({"protocol": 1, "type": "chunk", "stream": "stdout" if index == 0 else "stderr",
                  "data": base64.b64encode(kept).decode("ascii")})
def usage():
    total = 0
    entries = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        entries += len(dirs) + len(files)
        if entries > entry_limit: return total, entries
        dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(base, name))]
        for name in files:
            path = os.path.join(base, name)
            try:
                if not os.path.islink(path) and os.path.isfile(path):
                    total += os.path.getsize(path)
                    if total > workspace_limit: return total, entries
            except OSError: pass
    return total, entries
class SnapshotWriter:
    def __init__(self):
        self.buffer = bytearray()
        self.total = 0
    def write(self, data):
        self.total += len(data)
        if self.total > archive_limit: raise ValueError("workspace snapshot archive limit")
        self.buffer.extend(data)
        while len(self.buffer) >= 4096:
            chunk = bytes(self.buffer[:4096])
            del self.buffer[:4096]
            emit({"protocol": 1, "type": "snapshot_chunk", "data": base64.b64encode(chunk).decode("ascii")})
        return len(data)
    def flush(self):
        if self.buffer:
            emit({"protocol": 1, "type": "snapshot_chunk", "data": base64.b64encode(bytes(self.buffer)).decode("ascii")})
            self.buffer.clear()
def snapshot():
    archive = SnapshotWriter()
    count = 0
    with tarfile.open(fileobj=archive, mode="w|") as tar:
        for base, dirs, files in os.walk(root, topdown=True, followlinks=False):
            dirs.sort(); files.sort()
            for name in list(dirs) + files:
                path = os.path.join(base, name)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                info = os.lstat(path)
                item = tarfile.TarInfo(rel)
                item.mode = 0o700 if stat.S_ISDIR(info.st_mode) else 0o600
                item.mtime = int(info.st_mtime)
                count += 1
                if count > entry_limit: raise ValueError("workspace entry limit")
                if stat.S_ISLNK(info.st_mode):
                    item.type = tarfile.SYMTYPE
                    item.linkname = os.readlink(path)
                    tar.addfile(item)
                    if name in dirs: dirs.remove(name)
                elif stat.S_ISDIR(info.st_mode):
                    item.type = tarfile.DIRTYPE
                    tar.addfile(item)
                elif stat.S_ISREG(info.st_mode):
                    item.size = info.st_size
                    with open(path, "rb") as source: tar.addfile(item, source)
                else:
                    raise ValueError("unsupported workspace file type")
    archive.flush()
try:
    shutil.copytree(seed, root, dirs_exist_ok=True, symlinks=True)
    initial_size, initial_entries = usage()
    if initial_size > workspace_limit or initial_entries > entry_limit:
        raise ValueError("existing workspace exceeds quota")
except Exception:
    emit({"protocol": 1, "type": "done", "exit_code": 122, "timed_out": False,
          "quota_exceeded": True, "duration_ms": int((time.monotonic() - started) * 1000),
          "output_truncated": False})
    sys.exit(0)
argv = payload["argv"]
timeout = float(payload["timeout_seconds"])
proc = subprocess.Popen(argv, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, start_new_session=True, shell=False,
                        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": root,
                             "TMPDIR": "/tmp", "LANG": "C.UTF-8"})
threads = [threading.Thread(target=drain, args=(proc.stdout, out, 0), daemon=True),
           threading.Thread(target=drain, args=(proc.stderr, err, 1), daemon=True)]
for thread in threads: thread.start()
timed_out = False
quota = False
deadline = started + timeout
while proc.poll() is None:
    if time.monotonic() >= deadline:
        timed_out = True
    else:
        used, entries = usage()
        quota = used > workspace_limit or entries > entry_limit
    if timed_out or quota:
        try: os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError: pass
        try: proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait()
        break
    time.sleep(0.05)
for thread in threads: thread.join(timeout=2)
if proc.poll() is None:
    try: os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError: pass
    proc.wait()
used, entries = usage()
quota = quota or used > workspace_limit or entries > entry_limit
code = 124 if timed_out else (122 if quota else int(proc.returncode))
snapshot_error = False
if not quota:
    try: snapshot()
    except Exception: snapshot_error = True
emit({"protocol": 1, "type": "done", "exit_code": code, "timed_out": timed_out,
      "quota_exceeded": quota, "snapshot_error": snapshot_error,
      "duration_ms": int((time.monotonic() - started) * 1000), "output_truncated": any(truncated)})
'''


_COMMAND_RUNNER = r'''import base64, json, os, signal, subprocess, sys, threading, time
payload = json.loads(sys.argv[1])
argv = payload["argv"]
timeout = float(payload["timeout_seconds"])
limit = int(payload["output_bytes"])
workspace_limit = int(payload["workspace_bytes"])
entry_limit = int(payload["workspace_entries"])
started = time.monotonic()
out = bytearray()
err = bytearray()
truncated = [False, False]
guard = threading.Lock()
wire_guard = threading.Lock()
def emit(event):
    with wire_guard:
        sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
        sys.stdout.flush()
def drain(pipe, target, index):
    while True:
        data = os.read(pipe.fileno(), 4096)
        if not data:
            return
        with guard:
            space = limit - len(target)
            kept = data[:space] if space > 0 else b""
            if kept:
                target.extend(kept)
            if len(data) > max(space, 0):
                truncated[index] = True
        if kept:
            emit({"protocol": 1, "type": "chunk", "stream": "stdout" if index == 0 else "stderr",
                  "data": base64.b64encode(kept).decode("ascii")})
def usage():
    total = 0
    entries = 0
    for root, dirs, files in os.walk("/workspace", followlinks=False):
        entries += len(dirs) + len(files)
        if entries > entry_limit: return total, entries
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for name in files:
            path = os.path.join(root, name)
            try:
                if not os.path.islink(path):
                    total += os.path.getsize(path)
                    if total > workspace_limit: return total, entries
            except OSError:
                pass
    return total, entries
proc = subprocess.Popen(argv, cwd="/workspace", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, start_new_session=True, shell=False,
                        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/workspace",
                             "TMPDIR": "/tmp", "LANG": "C.UTF-8"})
threads = [threading.Thread(target=drain, args=(proc.stdout, out, 0), daemon=True),
           threading.Thread(target=drain, args=(proc.stderr, err, 1), daemon=True)]
for thread in threads: thread.start()
timed_out = False
quota = False
deadline = started + timeout
while proc.poll() is None:
    if time.monotonic() >= deadline:
        timed_out = True
    else:
        used, entries = usage()
        if used > workspace_limit or entries > entry_limit:
            quota = True
    if timed_out or quota:
        try: os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError: pass
        try: proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait()
        break
    time.sleep(0.05)
for thread in threads: thread.join(timeout=2)
if proc.poll() is None:
    try: os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError: pass
    proc.wait()
used, entries = usage()
quota = quota or used > workspace_limit or entries > entry_limit
code = 124 if timed_out else (122 if quota else int(proc.returncode))
emit({"protocol": 1, "type": "done", "exit_code": code, "timed_out": timed_out,
      "quota_exceeded": quota, "duration_ms": int((time.monotonic() - started) * 1000),
      "output_truncated": any(truncated)})
'''


_FILE_HELPER = r'''import base64, hashlib, json, os, shutil, sys
from pathlib import Path, PurePosixPath
p = json.loads(sys.argv[1])
root = Path("/workspace").resolve()
def safe(rel, allow_root=False):
    if not isinstance(rel, str) or "\x00" in rel or len(rel) > 512:
        raise ValueError("文件路径无效")
    if rel == "" and allow_root: return root
    raw = PurePosixPath(rel)
    if raw.is_absolute() or rel.startswith(("~", "/")) or not raw.parts or any(x in {".", ".."} for x in raw.parts):
        raise ValueError("文件路径无效或越过 Bot 工作区边界")
    cur = root
    for part in raw.parts:
        cur = cur / part
        if cur.is_symlink(): raise ValueError("Bot 工作区不允许穿过符号链接访问文件")
    resolved = cur.resolve(strict=False)
    try: resolved.relative_to(root)
    except ValueError: raise ValueError("文件路径越过 Bot 工作区边界")
    return cur
def usage():
    total = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(base, d))]
        for name in files:
            item = os.path.join(base, name)
            try:
                if not os.path.islink(item): total += os.path.getsize(item)
            except OSError: pass
    return total
try:
    op, rel = p["op"], p.get("path", "")
    target = safe(rel, allow_root=(op == "list"))
    result = {}
    if op == "list":
        if not target.is_dir(): raise ValueError("目标不是目录")
        entries = []
        for item in sorted(target.iterdir(), key=lambda x: x.name)[:500]:
            link = item.is_symlink()
            entries.append({"name": item.name, "path": item.relative_to(root).as_posix(),
                            "is_dir": item.is_dir() and not link,
                            "size_bytes": 0 if link or item.is_dir() else item.stat().st_size})
        result = {"entries": entries}
    elif op == "read":
        if not target.is_file() or target.is_symlink(): raise FileNotFoundError("文件不存在或不是普通文件")
        data = target.read_bytes()
        if len(data) > 1048576: raise ValueError("单个文件最大为 1 MiB")
        content = data.decode("utf-8")
        result = {"file": {"path": rel, "content": content, "size_bytes": len(data),
                           "sha256": hashlib.sha256(data).hexdigest()}}
    elif op == "write":
        data = base64.b64decode(p.get("content_b64", ""), validate=True)
        if len(data) > 1048576: raise ValueError("单个文件最大为 1 MiB")
        target.parent.mkdir(parents=True, exist_ok=True)
        target = safe(rel)
        if target.exists() and (not target.is_file() or target.is_symlink()): raise ValueError("只能覆盖普通文件")
        old = target.stat().st_size if target.exists() else 0
        if usage() - old + len(data) > 268435456: raise ValueError("Bot 工作区容量已达到上限")
        tmp = target.with_name("." + target.name + ".write.tmp")
        with tmp.open("wb") as stream: stream.write(data)
        os.replace(tmp, target)
        result = {"file": {"path": rel, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}}
    elif op == "delete":
        if not target.exists() and not target.is_symlink(): raise FileNotFoundError("Bot 工作区文件不存在")
        if target.is_symlink() or target.is_file(): target.unlink()
        elif target.is_dir(): shutil.rmtree(target)
        else: raise ValueError("无法删除此文件类型")
    else: raise ValueError("未知文件操作")
    print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, separators=(",", ":")))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)[:300]}, ensure_ascii=False, separators=(",", ":")))
    sys.exit(2)
'''
