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
import ipaddress
import json
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import threading
import time
import tarfile
import tempfile
from urllib.parse import urlsplit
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
MAX_SHARED_TRANSFER_BYTES = 10 * 1024 * 1024
MAX_SHARED_TRANSFER_BASE64_BYTES = 4 * ((MAX_SHARED_TRANSFER_BYTES + 2) // 3)
MAX_WORKSPACE_BYTES = 256 * 1024 * 1024
MAX_WORKSPACE_ENTRIES = 10_000
MAX_LIST_ENTRIES = 500
CUA_DRIVER_VERSION = "0.58.1"
BASE_DESKTOP_IMAGE = (
    "ghcr.io/trycua/linux:24.04@sha256:"
    "a54f40c5d5153d7d93b401081282d0aadc143bfb4352ea4efe65a3b135a0ae01"
)
DEFAULT_IMAGE = "localhost/aleggo-efango/bot-desktop:0.58.1-2"
LEGACY_DEFAULT_IMAGES = frozenset({"python:3.12-alpine", "localhost/aleggo-efango/bot-desktop:0.58.1-1"})
EGRESS_LABEL = "com.aleggo.bot-egress"
EGRESS_VERSION = "public-only-v1"
EGRESS_PROXY = "http://aleggo-egress:3128"
_EGRESS_MARKER = "com.aleggo.egress-proxy"
DESKTOP_IMAGE_LABEL = "com.aleggo.bot-desktop"
DESKTOP_DRIVER_LABEL = "com.aleggo.cua-driver"
DESKTOP_BUILD_CONTEXT = BACKEND_ROOT / "docker" / "bot-computer"
CUA_EXECUTABLE = "/usr/local/libexec/aleggo/cua-driver"
CUA_SOCKET = "/run/cua-desktop/aleggo-cua.sock"
INTERNAL_VIEWER_PORT = 6901
MAX_DESKTOP_SCREEN_BYTES = 4 * 1024 * 1024
DESKTOP_TOOLS = frozenset(
    {
        "click",
        "double_click",
        "right_click",
        "type_text",
        "press_key",
        "hotkey",
        "scroll",
        "get_desktop_state",
        "get_accessibility_tree",
        "list_windows",
        "launch_app",
    }
)
DESKTOP_ACTION_TOOLS = frozenset({"click", "type_text", "press_key", "hotkey", "scroll"})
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


def normalize_desktop_action(tool_name: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Validate the small, explicit set of desktop actions exposed to users and Bots."""
    if tool_name not in DESKTOP_ACTION_TOOLS or not isinstance(arguments, dict):
        raise ComputerRuntimeError("不支持此 Bot 桌面操作", 400)

    target = {"kind": "desktop", "display_id": "primary"}
    if tool_name == "click":
        allowed = {"x", "y", "mouse_button", "click_count"}
        if set(arguments) - allowed:
            raise ComputerRuntimeError("点击参数包含不支持的字段", 400)
        x, y = arguments.get("x"), arguments.get("y")
        button = arguments.get("mouse_button", "left")
        count = arguments.get("click_count", 1)
        if (
            isinstance(x, bool)
            or not isinstance(x, int)
            or isinstance(y, bool)
            or not isinstance(y, int)
            or not 0 <= x <= 8192
            or not 0 <= y <= 8192
        ):
            raise ComputerRuntimeError("点击坐标必须是 0–8192 之间的整数", 400)
        if button not in {"left", "right", "middle"}:
            raise ComputerRuntimeError("点击按键必须是 left、right 或 middle", 400)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 3:
            raise ComputerRuntimeError("点击次数必须是 1–3", 400)
        return "click", {
            "x": x,
            "y": y,
            "button": button,
            "count": count,
            "target": target,
            "delivery_mode": "foreground",
        }

    if tool_name == "type_text":
        if set(arguments) != {"text"}:
            raise ComputerRuntimeError("文本输入参数无效", 400)
        value = arguments.get("text")
        if not isinstance(value, str) or len(value) > 4000 or "\x00" in value:
            raise ComputerRuntimeError("输入文本不能为空字符且最多 4000 字符", 400)
        return "type_text", {"text": value, "target": target}

    if tool_name == "press_key":
        if set(arguments) != {"key"}:
            raise ComputerRuntimeError("按键参数无效", 400)
        key = arguments.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,32}", key):
            raise ComputerRuntimeError("按键名称格式无效", 400)
        return "press_key", {"key": key, "target": target}

    if tool_name == "hotkey":
        if set(arguments) != {"keys"}:
            raise ComputerRuntimeError("快捷键参数无效", 400)
        keys = arguments.get("keys")
        if (
            not isinstance(keys, list)
            or not 2 <= len(keys) <= 4
            or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,32}", key) for key in keys)
        ):
            raise ComputerRuntimeError("快捷键必须包含 2–4 个有效按键名称", 400)
        return "hotkey", {"keys": keys, "target": target}

    if set(arguments) != {"x", "y", "direction", "pixels"}:
        raise ComputerRuntimeError("滚动参数无效", 400)
    x, y = arguments.get("x"), arguments.get("y")
    direction, pixels = arguments.get("direction"), arguments.get("pixels")
    if (
        isinstance(x, bool)
        or not isinstance(x, int)
        or isinstance(y, bool)
        or not isinstance(y, int)
        or not 0 <= x <= 8192
        or not 0 <= y <= 8192
    ):
        raise ComputerRuntimeError("滚动坐标必须是 0–8192 之间的整数", 400)
    if direction not in {"up", "down", "left", "right"}:
        raise ComputerRuntimeError("滚动方向无效", 400)
    if isinstance(pixels, bool) or not isinstance(pixels, int) or not 1 <= pixels <= 2000:
        raise ComputerRuntimeError("滚动像素数必须是 1–2000", 400)
    # CUA Driver's scroll tool accepts wheel increments. Keep the public API in
    # pixels and map to a bounded number of wheel increments.
    amount = max(1, min(20, round(pixels / 100)))
    return "scroll", {
        "x": x,
        "y": y,
        "direction": direction,
        "by": "line",
        "amount": amount,
        "target": target,
        "delivery_mode": "foreground",
    }


def _bounded_capture(
    argv: list[str],
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    env: dict[str, str] | None = None,
    on_output: Callable[[str, bytes], None] | None = None,
    scope_key: tuple[str, str] | None = None,
    pass_fds: tuple[int, ...] = (),
    stdin_data: bytes | None = None,
) -> _Capture:
    """Run argv without a shell and drain both pipes while bounding retained output."""
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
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
    stdin_thread = None
    if stdin_data is not None:
        def write_stdin() -> None:
            try:
                if process.stdin is not None:
                    view = memoryview(stdin_data)
                    while view:
                        written = process.stdin.write(view[:64 * 1024])
                        if written is None or written <= 0:
                            break
                        view = view[written:]
                    process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                if process.stdin is not None:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass

        stdin_thread = threading.Thread(target=write_stdin, daemon=True)
        stdin_thread.start()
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
    if stdin_thread is not None:
        stdin_thread.join(timeout=2)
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
    runtime_mode = "persistent-desktop"

    def __init__(self, host: str | None = None, image: str | None = None) -> None:
        self.host = host or os.environ.get("BOT_COMPUTER_DOCKER_HOST", "unix:///var/run/docker.sock")
        configured_image = image.strip() if image is not None else os.environ.get("BOT_COMPUTER_IMAGE", "").strip()
        self.image = (
            configured_image
            if image is not None
            else DEFAULT_IMAGE
            if configured_image in {"", *LEGACY_DEFAULT_IMAGES}
            else configured_image
        )
        if self.image != DEFAULT_IMAGE:
            self.runtime_mode = "persistent-container"
        self.is_remote_host = self.host.startswith("ssh://")
        self._validate_host(self.host)
        if not _IMAGE_RE.fullmatch(self.image) or ".." in self.image:
            raise ComputerUnavailable("BOT_COMPUTER_IMAGE 格式无效")
        self.binary = shutil.which("docker")

    @staticmethod
    def _validate_host(host: str) -> None:
        if host.startswith("unix://"):
            socket_path = host[len("unix://") :]
            if not socket_path.startswith("/") or ".." in Path(socket_path).parts or "\x00" in socket_path:
                raise ComputerUnavailable("BOT_COMPUTER_DOCKER_HOST 的 Unix socket 路径无效")
            return
        if host.startswith("ssh://"):
            try:
                parsed = urlsplit(host)
                port = parsed.port
            except ValueError as exc:
                raise ComputerUnavailable("BOT_COMPUTER_DOCKER_HOST 的 SSH 地址无效") from exc
            if (
                parsed.scheme != "ssh"
                or not parsed.hostname
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
                or parsed.password is not None
                or (port is not None and not 1 <= port <= 65535)
                or not re.fullmatch(r"[A-Za-z0-9_.:-]+", parsed.hostname)
                or (parsed.username is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+", parsed.username))
            ):
                raise ComputerUnavailable(
                    "BOT_COMPUTER_DOCKER_HOST 必须是 unix:///绝对路径 或 ssh://user@host[:port]"
                )
            return
        raise ComputerUnavailable("BOT_COMPUTER_DOCKER_HOST 必须是 Unix socket 或 SSH Docker endpoint")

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
        stdin_data: bytes | None = None,
    ) -> _Capture:
        return _bounded_capture(
            self._argv(*args),
            timeout_seconds=timeout_seconds,
            max_output_bytes=output_limit,
            env=_docker_env(),
            on_output=on_output,
            stdin_data=stdin_data,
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
        return True, "SSH rootless Docker 可用" if self.is_remote_host else "rootless Docker 可用"

    def _command(self, *args: str, timeout_seconds: float = 15, output_limit: int = 8192) -> str:
        result = self._run(*args, timeout_seconds=timeout_seconds, output_limit=output_limit)
        if result.timed_out:
            raise ComputerUnavailable("Docker 操作超时")
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()[:600]
            raise ComputerRuntimeError(f"Docker 操作失败：{detail or '未知错误'}", 503)
        return result.stdout.strip()

    def _image_ready(self) -> None:
        check = self._run(
            "image", "inspect", self.image, "--format", "{{json .}}", timeout_seconds=10, output_limit=64 * 1024
        )
        if check.exit_code == 0 and check.stdout.strip():
            try:
                image = json.loads(check.stdout)
                labels = image.get("Config", {}).get("Labels", {})
            except (TypeError, json.JSONDecodeError):
                labels = {}
            if self.image != DEFAULT_IMAGE or (
                labels.get(DESKTOP_IMAGE_LABEL) == "1"
                and labels.get(DESKTOP_DRIVER_LABEL) == CUA_DRIVER_VERSION
                and labels.get(EGRESS_LABEL) == EGRESS_VERSION
            ):
                return
            raise ComputerUnavailable("本机 Bot 桌面镜像标签与固定的 CUA Driver 版本不匹配")

        if self.image == DEFAULT_IMAGE:
            dockerfile = DESKTOP_BUILD_CONTEXT / "Dockerfile"
            if not dockerfile.is_file():
                raise ComputerUnavailable("Bot 桌面 Dockerfile 不存在；无法构建固定版本的 CUA 桌面镜像")
            self._command(
                "build",
                "--pull",
                "--tag",
                self.image,
                "--file",
                str(dockerfile),
                str(DESKTOP_BUILD_CONTEXT),
                timeout_seconds=1200,
                output_limit=MAX_OUTPUT_BYTES_PER_STREAM,
            )
        else:
            self._command("pull", self.image, timeout_seconds=300, output_limit=16 * 1024)

        verified = self._run(
            "image", "inspect", self.image, "--format", "{{json .}}", timeout_seconds=10, output_limit=64 * 1024
        )
        try:
            image = json.loads(verified.stdout)
            labels = image.get("Config", {}).get("Labels", {})
        except (TypeError, json.JSONDecodeError):
            labels = {}
        if verified.exit_code != 0 or not verified.stdout.strip():
            raise ComputerUnavailable("Bot 电脑镜像拉取或构建后仍无法核验")
        if self.image == DEFAULT_IMAGE and (
            labels.get(DESKTOP_IMAGE_LABEL) != "1" or labels.get(DESKTOP_DRIVER_LABEL) != CUA_DRIVER_VERSION
            or labels.get(EGRESS_LABEL) != EGRESS_VERSION
        ):
            raise ComputerUnavailable("Bot 桌面镜像构建完成，但 CUA Driver 标签无法核验")

    @staticmethod
    def _network_name(row: BotComputer) -> str:
        digest = identity_digest(row.case_id, row.bot_slug)[:24]
        return f"leggo-net-{digest}-g{row.generation}"

    def _network_details(self, name: str) -> dict | None:
        inspected = self._run("network", "inspect", name, "--format", "{{json .}}", timeout_seconds=8)
        if inspected.exit_code != 0:
            if self._resource_missing(inspected):
                return None
            raise ComputerUnavailable("无法核验 Bot 容器网络")
        try:
            return json.loads(inspected.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ComputerUnavailable("Bot 容器网络信息无效") from exc

    def _ensure_network(self, row: BotComputer) -> str:
        name = self._network_name(row)
        scope = identity_digest(row.case_id, row.bot_slug)[:24]
        desktop = self.image == DEFAULT_IMAGE
        network = self._network_details(name)
        if network is not None:
            labels = network.get("Labels") or {}
            options = network.get("Options") or {}
            if (network.get("Driver") != "bridge" or labels.get("com.aleggo.bot-computer") != "true"
                or labels.get("com.aleggo.scope") != scope):
                raise ComputerUnavailable("Bot 专属网络与当前案卷/Bot 的安全标签不匹配")
            correct = (
                network.get("Internal") is desktop
                and options.get("com.docker.network.bridge.enable_icc") == ("true" if desktop else "false")
                and (not desktop or options.get("com.docker.network.bridge.gateway_mode_ipv4") == "isolated")
            )
            if correct:
                return name
            if not desktop or network.get("Internal") is not False:
                raise ComputerUnavailable("Bot 网络隔离策略不匹配")
            # Replace only a validated old bridge and container. The named
            # workspace volume is reused.
            self._remove_owned_container(row)
            self._command("network", "rm", name, timeout_seconds=20)
        options = ["--opt", f"com.docker.network.bridge.enable_icc={'true' if desktop else 'false'}"]
        if desktop:
            options += ["--internal", "--ipv6=false", "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated"]
        self._command(
            "network", "create", "--driver", "bridge", *options,
            "--label", "com.aleggo.bot-computer=true", "--label", f"com.aleggo.scope={scope}",
            name, timeout_seconds=15,
        )
        return name

    def _proxy_name(self, row: BotComputer) -> str:
        return self._network_name(row).replace("leggo-net-", "leggo-egress-", 1)

    def _proxy_details(self, row: BotComputer) -> dict | None:
        result = self._run("container", "inspect", self._proxy_name(row), "--format", "{{json .}}",
                           timeout_seconds=8, output_limit=64 * 1024)
        if result.exit_code:
            if self._resource_missing(result):
                return None
            raise ComputerUnavailable("无法核验 Bot 出口代理")
        try:
            data = json.loads(result.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ComputerUnavailable("Bot 出口代理信息无效") from exc
        labels = data.get("Config", {}).get("Labels") or {}
        if labels.get(_EGRESS_MARKER) != EGRESS_VERSION or labels.get("com.aleggo.scope") != identity_digest(row.case_id, row.bot_slug)[:24]:
            raise ComputerUnavailable("Bot 出口代理名称已被其他容器占用")
        return data

    def _remove_proxy(self, row: BotComputer) -> None:
        if self._proxy_details(row) is not None:
            self._command("container", "rm", "--force", self._proxy_name(row), timeout_seconds=20)

    def _ensure_proxy(self, row: BotComputer, network_name: str) -> None:
        if self.image != DEFAULT_IMAGE:
            return
        via_docker_proxy = "1" if os.environ.get("BOT_COMPUTER_EGRESS_USE_DOCKER_PROXY") == "1" else "0"
        proxy_env = f"ALEGGO_EGRESS_USE_DOCKER_PROXY={via_docker_proxy}"
        proxy = self._proxy_details(row)
        if proxy:
            networks = proxy.get("NetworkSettings", {}).get("Networks") or {}
            config = proxy.get("HostConfig") or {}
            safe = (
                set(networks) == {"bridge", network_name}
                and "aleggo-egress" in (networks[network_name].get("Aliases") or [])
                and proxy.get("Config", {}).get("Image") == self.image
                and proxy_env in (proxy.get("Config", {}).get("Env") or [])
                and not proxy.get("Mounts") and not config.get("PortBindings")
                and config.get("ReadonlyRootfs") is True
                and "ALL" in (config.get("CapDrop") or [])
            )
            if safe and proxy.get("State", {}).get("Running") is True:
                return
            self._remove_proxy(row)
        network = self._network_details(network_name)
        candidates = (network or {}).get("IPAM", {}).get("Config", [])
        try:
            subnet = next(str(ipaddress.IPv4Network(item["Subnet"])) for item in candidates if ":" not in item["Subnet"])
        except (KeyError, ValueError, StopIteration) as exc:
            raise ComputerUnavailable("无法确定 Bot 出口代理的专属子网") from exc
        name = self._proxy_name(row)
        scope = identity_digest(row.case_id, row.bot_slug)[:24]
        self._command(
            "container", "create", "--name", name, "--network", "bridge", "--read-only",
            "--user", "65534:65534", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--pids-limit", "48", "--memory", "134217728", "--cpus", "0.5",
            "--label", f"{_EGRESS_MARKER}={EGRESS_VERSION}", "--label", f"com.aleggo.scope={scope}",
            "--env", f"ALEGGO_DESKTOP_SUBNET={subnet}", "--env", proxy_env, "--entrypoint", "/usr/bin/python3",
            self.image, "-I", "/usr/local/libexec/aleggo/egress_proxy.py", timeout_seconds=20,
        )
        try:
            self._command("network", "connect", "--alias", "aleggo-egress", network_name, name, timeout_seconds=15)
            self._command("start", name, timeout_seconds=20)
            for _ in range(10):
                ready = self._run(
                    "exec", name, "/usr/bin/python3", "-Ic",
                    "import socket; socket.create_connection(('127.0.0.1', 3128), 0.5).close()",
                    timeout_seconds=2, output_limit=1024,
                )
                if ready.exit_code == 0 and not ready.timed_out:
                    break
                time.sleep(0.2)
            else:
                raise ComputerUnavailable("Bot 出口代理未就绪，桌面没有启动")
        except ComputerRuntimeError:
            self._remove_proxy(row)
            raise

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

    def _assert_owned_volume(self, row: BotComputer) -> None:
        if not row.volume_name:
            raise ComputerUnavailable("Bot 工作区卷名称未初始化")
        result = self._run("volume", "inspect", row.volume_name, "--format", "{{json .}}", timeout_seconds=8)
        if result.exit_code != 0:
            raise ComputerUnavailable("Bot 工作区卷无法核验")
        try:
            volume = json.loads(result.stdout)
            labels = volume.get("Labels") or {}
        except (TypeError, json.JSONDecodeError) as exc:
            raise ComputerUnavailable("Bot 工作区卷信息无效") from exc
        if (
            labels.get("com.aleggo.bot-computer") != "true"
            or labels.get("com.aleggo.scope") != identity_digest(row.case_id, row.bot_slug)[:24]
        ):
            raise ComputerUnavailable("Bot 工作区卷不属于当前案卷/Bot")

    @staticmethod
    def _resource_missing(result: _Capture) -> bool:
        message = (result.stderr or result.stdout).lower()
        return any(fragment in message for fragment in ("no such", "not found", "does not exist"))

    def start(self, row: BotComputer) -> None:
        available, reason = self.availability()
        if not available:
            raise ComputerUnavailable(reason)
        self._image_ready()
        network_name = self._ensure_network(row)
        self._ensure_proxy(row, network_name)
        state = self._state(row)
        if state in {"running", "paused", "stopped"}:
            if self._container_matches_runtime(row, network_name):
                if state == "running":
                    self._wait_for_desktop(row)
                    return
                if state == "paused":
                    self._command("unpause", row.container_name or "", timeout_seconds=10)
                    self._wait_for_desktop(row)
                    return
                self._command("start", row.container_name or "", timeout_seconds=15)
                self._wait_for_desktop(row)
                return
            self._remove_owned_container(row)
            state = "missing"
        if state == "unknown":
            raise ComputerUnavailable("无法核验 Bot 电脑容器状态")
        if state == "missing":
            volume_exists = self._volume_exists(row)
            if volume_exists:
                self._assert_owned_volume(row)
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
            self._create_container(row, network_name)
        self._command("start", row.container_name or "", timeout_seconds=15)
        if self._state(row) != "running":
            raise ComputerUnavailable("Docker 未能启动 Bot 电脑")
        self._wait_for_desktop(row)

    def _container_matches_runtime(self, row: BotComputer, network_name: str) -> bool:
        if not row.container_name or not row.volume_name:
            return False
        inspected = self._run(
            "container", "inspect", row.container_name, "--format", "{{json .}}", timeout_seconds=8, output_limit=64 * 1024
        )
        if inspected.exit_code != 0:
            return False
        try:
            data = json.loads(inspected.stdout)
        except (TypeError, json.JSONDecodeError):
            raise ComputerUnavailable("无法核验 Bot 桌面容器配置")
        labels = data.get("Config", {}).get("Labels") or {}
        host = data.get("HostConfig") or {}
        mounts = data.get("Mounts") or []
        scope = identity_digest(row.case_id, row.bot_slug)[:24]
        owned = labels.get("com.aleggo.bot-computer") == "true" and labels.get("com.aleggo.scope") == scope
        if not owned:
            raise ComputerUnavailable("Bot 桌面名称已被不属于当前案卷/Bot 的容器占用")
        desktop_image = self.image == DEFAULT_IMAGE
        home_destination = "/home/cua" if desktop_image else "/workspace"
        home_mount = next(
            (item for item in mounts if item.get("Destination") == home_destination),
            None,
        )
        networks = data.get("NetworkSettings", {}).get("Networks") or {}
        network_options = host.get("NetworkMode") == network_name and set(networks) == {network_name}
        hardening_ok = (
            bool(host.get("ReadonlyRootfs")) is False
            and int(host.get("PidsLimit") or 0) >= 1024
            and int(host.get("Memory") or 0) >= 2 * 1024 * 1024 * 1024
            and "ALL" in (host.get("CapDrop") or [])
            and (
                not desktop_image
                or {"CHOWN", "SETUID", "SETGID"}.issubset(set(host.get("CapAdd") or []))
            )
            and "no-new-privileges:true" in (host.get("SecurityOpt") or [])
        )
        return (
            data.get("Config", {}).get("Image") == self.image
            and (
                not desktop_image
                or labels.get(DESKTOP_IMAGE_LABEL) == "1"
                and labels.get(DESKTOP_DRIVER_LABEL) == CUA_DRIVER_VERSION
                and labels.get(EGRESS_LABEL) == EGRESS_VERSION
            )
            and network_options
            and home_mount is not None
            and home_mount.get("Type") == "volume"
            and home_mount.get("Name") == row.volume_name
            and home_mount.get("RW") is True
            and hardening_ok
        )

    def _remove_owned_container(self, row: BotComputer) -> None:
        if not row.container_name:
            return
        inspect = self._run("container", "inspect", row.container_name, "--format", "{{json .Config.Labels}}", timeout_seconds=8)
        if inspect.exit_code != 0:
            if self._resource_missing(inspect):
                return
            raise ComputerUnavailable("无法确认 Bot 桌面容器已销毁")
        try:
            labels = json.loads(inspect.stdout) or {}
        except (TypeError, json.JSONDecodeError) as exc:
            raise ComputerUnavailable("无法核验 Bot 桌面容器所有权") from exc
        if (
            labels.get("com.aleggo.bot-computer") != "true"
            or labels.get("com.aleggo.scope") != identity_digest(row.case_id, row.bot_slug)[:24]
        ):
            raise ComputerUnavailable("Bot 桌面名称已被不属于当前案卷/Bot 的容器占用")
        self._command("container", "rm", "--force", row.container_name, timeout_seconds=20)

    def _create_container(self, row: BotComputer, network_name: str) -> None:
        if not row.container_name or not row.volume_name:
            raise ComputerUnavailable("Bot 电脑资源名称未初始化")
        self._image_ready()
        is_desktop = self.image == DEFAULT_IMAGE
        home_mount = "/home/cua" if is_desktop else "/workspace"
        workdir = "/home/cua/workspace" if is_desktop else "/workspace"
        labels = [
            "--label",
            "com.aleggo.bot-computer=true",
            "--label",
            f"com.aleggo.scope={identity_digest(row.case_id, row.bot_slug)[:24]}",
        ]
        if is_desktop:
            labels.extend(
                [
                    "--label",
                    f"{DESKTOP_IMAGE_LABEL}=1",
                    "--label",
                    f"{DESKTOP_DRIVER_LABEL}={CUA_DRIVER_VERSION}",
                    "--label", f"{EGRESS_LABEL}={EGRESS_VERSION}",
                ]
            )
        args = [
            "container",
            "create",
            "--name",
            row.container_name,
            *labels,
            "--network",
            network_name,
            "--hostname",
            "bot-desktop",
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            "1024",
            "--memory",
            "2147483648",
            "--memory-swap",
            "2147483648",
            "--cpus",
            "2",
            "--shm-size",
            "1g",
            "--tmpfs",
            "/tmp:rw,exec,nosuid,nodev,size=67108864",
            "--mount",
            f"type=volume,src={row.volume_name},dst={home_mount}",
            "--workdir",
            workdir,
            "--env",
            f"HOME={'/home/cua' if is_desktop else '/workspace'}",
            "--env",
            "TMPDIR=/tmp",
        ]
        if is_desktop:
            for variable in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                args.extend(["--env", f"{variable}={EGRESS_PROXY}"])
            for variable in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
                args.extend(["--env", f"{variable}="])
            # The upstream entrypoint prepares an owned /run directory and
            # supervisord starts desktop processes as cua/messagebus. These
            # namespace-scoped capabilities are only needed during setup and
            # UID/GID transitions; the desktop processes do not receive them.
            args.extend(["--cap-add", "CHOWN", "--cap-add", "SETUID", "--cap-add", "SETGID"])
            args.append(row.image or self.image)
        else:
            # Explicitly configured command-only images retain the old shell-free
            # sleep supervisor, but never advertise graphical desktop support.
            args.extend(
                [
                    "--entrypoint",
                    "python3",
                    row.image or self.image,
                    "-c",
                    "import time; time.sleep(2147483647)",
                ]
            )
        self._command(*args, timeout_seconds=30)

    def _cua_exec_prefix(self, row: BotComputer) -> list[str]:
        return [
            "exec",
            "--user",
            "1000:1000",
            "--env",
            "HOME=/home/cua",
            "--env",
            "DISPLAY=:1",
            "--env",
            "XDG_RUNTIME_DIR=/run/cua-desktop",
            "--env",
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/cua-desktop/bus",
            "--env",
            "CUA_DRIVER_BROWSER_NO_SANDBOX=1",
            row.container_name or "",
        ]

    def _wait_for_desktop(self, row: BotComputer) -> None:
        if self.image != DEFAULT_IMAGE:
            return
        deadline = time.monotonic() + 75
        last_reason = "CUA Driver 尚未就绪"
        while time.monotonic() < deadline:
            status = self._run(
                *self._cua_exec_prefix(row), CUA_EXECUTABLE, "status", "--socket", CUA_SOCKET,
                timeout_seconds=5, output_limit=2048,
            )
            if status.exit_code == 0 and not status.timed_out:
                return
            last_reason = (status.stderr or status.stdout).strip()[:180] or last_reason
            time.sleep(1)
        raise ComputerUnavailable(f"Bot 图形桌面已启动，但 CUA Driver 未在 75 秒内就绪：{last_reason}")

    def _cua_tool_call(
        self,
        row: BotComputer,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        screenshot_path: str | None = None,
    ) -> Any:
        if self.image != DEFAULT_IMAGE:
            raise ComputerUnavailable("当前 Bot 电脑镜像没有图形桌面")
        if row.image != DEFAULT_IMAGE:
            raise ComputerUnavailable("请重新启动 Bot 电脑以应用私网出口防护")
        if tool_name not in DESKTOP_TOOLS:
            raise ComputerRuntimeError("不支持此 Bot 桌面工具", 400)
        argv = [
            *self._cua_exec_prefix(row),
            CUA_EXECUTABLE,
            "call",
            tool_name,
            json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
            "--socket",
            CUA_SOCKET,
        ]
        if screenshot_path is not None:
            argv.extend(["--screenshot-out-file", screenshot_path])
        capture = self._run(*argv, timeout_seconds=35, output_limit=128 * 1024)
        if capture.timed_out:
            raise ComputerUnavailable("Bot 桌面操作超时；请刷新截图并重试")
        if capture.exit_code != 0 or capture.stdout_truncated:
            detail = (capture.stderr or capture.stdout).strip()[:400]
            raise ComputerUnavailable("CUA Driver 桌面操作失败" + (f"：{detail}" if detail else ""))
        output = capture.stdout.strip()
        if not output:
            return {"status": "completed"}
        try:
            return json.loads(output)
        except json.JSONDecodeError:
            # Some driver versions print a short human-readable result instead
            # of a JSON object. Keep it bounded and never treat it as a command.
            return {"output": output[:4096]}

    @staticmethod
    def _verify_png(data: bytes) -> None:
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
            raise ComputerUnavailable("CUA Driver 未返回有效 PNG 桌面截图")
        width, height = struct.unpack(">II", data[16:24])
        if not 1 <= width <= 8192 or not 1 <= height <= 8192:
            raise ComputerUnavailable("Bot 桌面截图尺寸超出安全上限")

    def desktop_observe(self, row: BotComputer) -> tuple[Any, bytes]:
        if self._state(row) != "running":
            raise ComputerConflict("Bot 电脑必须处于运行状态才能读取桌面")
        screenshot_path = f"/tmp/aleggo-desktop-{uuid4().hex}.png"
        try:
            state = self._cua_tool_call(
                row,
                "get_desktop_state",
                {},
                screenshot_path=screenshot_path,
            )
            capture = self._run(
                *self._cua_exec_prefix(row),
                "python3",
                "-c",
                "import base64,pathlib,sys; print(base64.b64encode(pathlib.Path(sys.argv[1]).read_bytes()).decode('ascii'))",
                screenshot_path,
                timeout_seconds=12,
                output_limit=((MAX_DESKTOP_SCREEN_BYTES + 2) // 3) * 4 + 16,
            )
            if capture.timed_out or capture.exit_code != 0 or capture.stdout_truncated:
                raise ComputerUnavailable("Bot 桌面截图读取失败")
            try:
                screenshot = base64.b64decode(capture.stdout.strip(), validate=True)
            except (ValueError, base64.binascii.Error) as exc:
                raise ComputerUnavailable("Bot 桌面截图编码无效") from exc
            if len(screenshot) > MAX_DESKTOP_SCREEN_BYTES:
                raise ComputerUnavailable("Bot 桌面截图超过 4 MiB 上限")
            self._verify_png(screenshot)
            return state, screenshot
        finally:
            self._run(
                *self._cua_exec_prefix(row),
                "rm",
                "-f",
                screenshot_path,
                timeout_seconds=5,
                output_limit=1024,
            )

    def desktop_screenshot(self, row: BotComputer) -> bytes:
        _state, screenshot = self.desktop_observe(row)
        return screenshot

    def desktop_call(self, row: BotComputer, tool_name: str, arguments: dict[str, Any]) -> Any:
        if self._state(row) != "running":
            raise ComputerConflict("Bot 电脑必须处于运行状态才能操作桌面")
        normalized_tool, normalized_arguments = normalize_desktop_action(tool_name, arguments)
        return self._cua_tool_call(row, normalized_tool, normalized_arguments)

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
        if self.image == DEFAULT_IMAGE:
            self.start(row)
            return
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
        self._remove_owned_container(row)
        self._remove_proxy(row)
        if row.volume_name:
            inspect = self._run("volume", "inspect", row.volume_name, "--format", "{{json .}}", timeout_seconds=8)
            if inspect.exit_code == 0:
                try:
                    volume = json.loads(inspect.stdout)
                    labels = volume.get("Labels") or {}
                except (TypeError, json.JSONDecodeError) as exc:
                    raise ComputerUnavailable("无法核验 Bot 桌面工作区卷") from exc
                if (
                    labels.get("com.aleggo.bot-computer") != "true"
                    or labels.get("com.aleggo.scope") != identity_digest(row.case_id, row.bot_slug)[:24]
                ):
                    raise ComputerUnavailable("工作区卷名称已被不属于当前案卷/Bot 的卷占用")
                self._command("volume", "rm", "--force", row.volume_name, timeout_seconds=20)
            elif not self._resource_missing(inspect):
                raise ComputerUnavailable("无法确认 Bot 桌面工作区卷已销毁")
        network_name = self._network_name(row)
        network = self._run("network", "inspect", network_name, "--format", "{{json .}}", timeout_seconds=8)
        if network.exit_code == 0:
            try:
                network_data = json.loads(network.stdout)
                labels = network_data.get("Labels") or {}
            except (TypeError, json.JSONDecodeError) as exc:
                raise ComputerUnavailable("无法核验 Bot 桌面专属网络") from exc
            if (
                labels.get("com.aleggo.bot-computer") != "true"
                or labels.get("com.aleggo.scope") != identity_digest(row.case_id, row.bot_slug)[:24]
            ):
                raise ComputerUnavailable("Bot 桌面网络名称已被不属于当前案卷/Bot 的网络占用")
            self._command("network", "rm", network_name, timeout_seconds=20)
        elif not self._resource_missing(network):
            raise ComputerUnavailable("无法确认 Bot 桌面专属网络已销毁")

    def exec(
        self,
        row: BotComputer,
        argv: list[str],
        timeout_seconds: int,
        output_callback: Callable[[str, bytes], None] | None = None,
    ) -> ProcessResult:
        if self.image == DEFAULT_IMAGE and row.image != DEFAULT_IMAGE:
            raise ComputerUnavailable("请重新启动 Bot 电脑以应用私网出口防护")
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
            *(["--user", "1000:1000"] if self.image == DEFAULT_IMAGE else []),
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
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_SHARED_TRANSFER_BASE64_BYTES + 16 * 1024:
            raise ComputerRuntimeError("Bot 工作区文件操作超过 10 MiB 限制", 413)
        capture = self._run(
            "exec",
            *(["--user", "1000:1000"] if self.image == DEFAULT_IMAGE else []),
            "-i",
            "--workdir",
            "/workspace",
            row.container_name or "",
            "python3",
            "-c",
            _FILE_HELPER,
            "-",
            timeout_seconds=20,
            output_limit=MAX_SHARED_TRANSFER_BASE64_BYTES + 64 * 1024,
            stdin_data=encoded,
        )
        if capture.timed_out or capture.exit_code not in {0, 2} or capture.stdout_truncated:
            raise ComputerUnavailable("Bot 工作区文件操作未能完成")
        try:
            response = json.loads(capture.stdout)
        except json.JSONDecodeError as exc:
            raise ComputerUnavailable("Bot 工作区未返回可核验的文件结果") from exc
        if not response.get("ok"):
            message = str(response.get("error") or "文件操作失败")[:300]
            raise ComputerRuntimeError(message, 400)
        return response.get("result", {})

    def _file_action_bytes(self, row: BotComputer, payload: dict[str, Any]) -> dict[str, Any]:
        """Alias documenting that this payload transports bytes through stdin."""
        if payload.get("op") not in {"read_bytes", "write_bytes"}:
            raise ComputerRuntimeError("二进制文件操作类型无效", 400)
        return self._file_action(row, payload)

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

    def read_file_bytes(self, row: BotComputer, relative_path: str) -> bytes:
        result = self._file_action_bytes(row, {"op": "read_bytes", "path": relative_path}).get("file", {})
        content_b64 = result.get("content_b64")
        if not isinstance(content_b64, str) or len(content_b64) > MAX_SHARED_TRANSFER_BASE64_BYTES:
            raise ComputerUnavailable("Bot 工作区返回的二进制文件超出大小限制")
        try:
            data = base64.b64decode(content_b64, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise ComputerUnavailable("Bot 工作区返回的二进制编码无效") from exc
        if len(data) > MAX_SHARED_TRANSFER_BYTES or result.get("size_bytes") != len(data):
            raise ComputerUnavailable("Bot 工作区返回的二进制文件大小不匹配")
        return data

    def write_file_bytes(self, row: BotComputer, relative_path: str, data: bytes) -> dict[str, Any]:
        if not isinstance(data, bytes):
            raise ComputerRuntimeError("二进制文件内容格式无效", 400)
        if len(data) > MAX_SHARED_TRANSFER_BYTES:
            raise ComputerRuntimeError("单个共享文件最大为 10 MiB", 413)
        result = self._file_action_bytes(
            row,
            {
                "op": "write_bytes",
                "path": relative_path,
                "content_b64": base64.b64encode(data).decode("ascii"),
            },
        ).get("file", {})
        if result.get("size_bytes") != len(data):
            raise ComputerUnavailable("Bot 工作区写入的二进制文件大小不匹配")
        return result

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

    def _base_with_config_fd(self, workspace: Path, config_fd: int | None, case_view_fd: int | None = None) -> list[str]:
        args = self._base(workspace)
        mounts = []
        for fd, destination in ((config_fd, "/mcp-stdio-config.json"), (case_view_fd, "/mcp-case-view.json")):
            if fd is None:
                continue
            try:
                import fcntl

                info = os.fstat(fd)
                f_get_seals = getattr(fcntl, "F_GET_SEALS", 1034)
                seals = fcntl.fcntl(fd, f_get_seals)
            except (ImportError, AttributeError, OSError) as exc:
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
                os.lseek(fd, 0, os.SEEK_SET)
            except OSError as exc:
                raise ComputerUnavailable("MCP stdio memfd 无法定位到开头") from exc
            mounts.extend(["--ro-bind-data", str(fd), destination])
        return [*args[:-1], *mounts, args[-1]]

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
        case_view_fd: int | None = None,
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
            [*self._base_with_config_fd(workspace, config_fd, case_view_fd), "python3", "-c", _BWRAP_RUNNER, payload],
            timeout_seconds=timeout_seconds + 15,
            max_output_bytes=16 * 1024,
            env=host_env,
            on_output=consume_protocol,
            scope_key=(row.case_id, row.bot_slug),
            pass_fds=tuple(fd for fd in (config_fd, case_view_fd) if fd is not None),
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

    def read_file_bytes(self, row: BotComputer, relative_path: str) -> bytes:
        root = self._file_root(row)
        target = _host_safe_path(root, relative_path)
        if not target.is_file() or target.is_symlink():
            raise ComputerRuntimeError("文件不存在或不是普通文件", 404)
        if target.stat().st_size > MAX_SHARED_TRANSFER_BYTES:
            raise ComputerRuntimeError("单个共享文件最大为 10 MiB", 413)
        data = target.read_bytes()
        if len(data) > MAX_SHARED_TRANSFER_BYTES:
            raise ComputerRuntimeError("单个共享文件最大为 10 MiB", 413)
        return data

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

    def write_file_bytes(self, row: BotComputer, relative_path: str, data: bytes) -> dict[str, Any]:
        if not isinstance(data, bytes):
            raise ComputerRuntimeError("二进制文件内容格式无效", 400)
        if len(data) > MAX_SHARED_TRANSFER_BYTES:
            raise ComputerRuntimeError("单个共享文件最大为 10 MiB", 413)
        root = self._file_root(row)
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
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(temp, flags, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(temp, target)
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
        return {"path": relative_path, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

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
            # Rows created before the graphical desktop runtime stored the
            # command-only image as their default. Upgrade that historical
            # default to the pinned desktop image on the next lifecycle call.
            historical_default = row.image in LEGACY_DEFAULT_IMAGES
            return DockerDriver(image=None if historical_default else row.image)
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
            elif row.status == "paused" and row.driver != "docker":
                return row
            elif row.status == "destroyed":
                row.generation += 1
                row.status = "stopped"
                row.tools_enabled = False
                row.desktop_control = "bot"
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
            driver = self._driver_for(row)
            if isinstance(driver, DockerDriver):
                row.image = driver.image
                row.runtime_mode = driver.runtime_mode
                driver.start(row)
            else:
                driver.resume(row)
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
                    row.desktop_control = "bot"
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
        if row is None or row.driver == "unselected":
            execution_location = "unselected"
        elif row.driver == "bwrap":
            execution_location = "local_bubblewrap"
        elif os.environ.get("BOT_COMPUTER_DOCKER_HOST", "unix:///var/run/docker.sock").startswith("ssh://"):
            execution_location = "remote_rootless_docker"
        else:
            execution_location = "local_rootless_docker"
        return {
            "case_id": case_id,
            "bot_slug": bot_slug,
            "status": row.status if row else "stopped",
            "driver": row.driver if row else "unselected",
            "runtime_mode": row.runtime_mode if row else "unavailable",
            "execution_location": execution_location,
            "persistent": bool(row and row.driver == "docker"),
            "tools_enabled": bool(row and row.tools_enabled),
            "desktop_control": row.desktop_control if row else "bot",
            "workspace": {"id": digest[:16], "root": "/workspace"},
            "limits": {
                "command_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
                "command_output_bytes_per_stream": MAX_OUTPUT_BYTES_PER_STREAM,
                "file_bytes_max": MAX_FILE_BYTES,
                "workspace_bytes_max": MAX_WORKSPACE_BYTES,
                "workspace_entries_max": MAX_WORKSPACE_ENTRIES,
                "network": "public-address-proxy" if row and row.image == DEFAULT_IMAGE else "isolated-runtime",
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
        *,
        for_bot: bool = False,
    ) -> ProcessResult:
        validated = validate_argv(argv)
        timeout = _normalize_timeout(timeout_seconds)
        with self._command_lock(case_id, bot_slug):
            with self._lock(case_id, bot_slug):
                row = self._require_row(session, case_id, bot_slug)
                session.refresh(row)
                if for_bot and (not row.tools_enabled or row.desktop_control == "human"):
                    raise ComputerConflict("人工接管中或 Bot 电脑工具未获授权")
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

    def desktop_observe(self, session: Session, case_id: str, bot_slug: str) -> tuple[Any, bytes]:
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能读取桌面")
            driver = self._driver_for(row)
            if not isinstance(driver, DockerDriver):
                raise ComputerUnavailable("图形桌面需要已启用 CUA 的 Docker Bot 电脑")
            state, screenshot = driver.desktop_observe(row)
            self._emit(row, "desktop_observed")
            return state, screenshot

    def desktop_screenshot(self, session: Session, case_id: str, bot_slug: str) -> bytes:
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能读取桌面")
            driver = self._driver_for(row)
            if not isinstance(driver, DockerDriver):
                raise ComputerUnavailable("图形桌面需要已启用 CUA 的 Docker Bot 电脑")
            screenshot = driver.desktop_screenshot(row)
            return screenshot

    def desktop_call(
        self,
        session: Session,
        case_id: str,
        bot_slug: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        for_bot: bool = False,
        require_human: bool = False,
    ) -> Any:
        normalize_desktop_action(tool_name, arguments)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            session.refresh(row)
            if for_bot and (not row.tools_enabled or row.desktop_control == "human"):
                raise ComputerConflict("人工接管中或 Bot 桌面工具未获授权")
            if require_human and row.desktop_control != "human":
                raise ComputerConflict("请先取得人工接管锁")
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能操作桌面")
            driver = self._driver_for(row)
            if not isinstance(driver, DockerDriver):
                raise ComputerUnavailable("图形桌面需要已启用 CUA 的 Docker Bot 电脑")
            result = driver.desktop_call(row, tool_name, arguments)
            self._emit(row, "desktop_action", tool_name=tool_name)
            return result

    def set_desktop_control(self, session: Session, case_id: str, bot_slug: str, control: str) -> str:
        from app.audit import write_audit

        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            session.refresh(row)
            if row.driver != "docker" or row.status != "running":
                raise ComputerConflict("只有运行中的图形桌面可以接管")
            if row.desktop_control != control:
                row.desktop_control = control
                row.updated_at = now_iso()
                session.add(row)
                write_audit(session, case_id=case_id, actor="user", action="bot_desktop_control_changed",
                            payload={"bot_slug": bot_slug, "control": control}, commit=False)
                session.commit()
                self._emit(row, "desktop_control_changed", control=control)
            return row.desktop_control

    def desktop_observe_for_bot(self, session: Session, case_id: str, bot_slug: str) -> tuple[Any, bytes]:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.desktop_observe(session, case_id, bot_slug)

    def desktop_call_for_bot(
        self,
        session: Session,
        case_id: str,
        bot_slug: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> Any:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.desktop_call(session, case_id, bot_slug, tool_name, arguments, for_bot=True)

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

    def read_file_bytes_for_bot(self, session: Session, case_id: str, bot_slug: str, path: str) -> bytes:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.read_file_bytes(session, case_id, bot_slug, path)

    def write_file_bytes_for_bot(
        self, session: Session, case_id: str, bot_slug: str, path: str, data: bytes
    ) -> dict[str, Any]:
        self.require_bot_tool_access(session, case_id, bot_slug)
        return self.write_file_bytes(session, case_id, bot_slug, path, data)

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

    def read_file_bytes(self, session: Session, case_id: str, bot_slug: str, path: str) -> bytes:
        relative_path = normalize_relative_path(path)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
            return self._driver_for(row).read_file_bytes(row, relative_path)

    def write_file_bytes(
        self, session: Session, case_id: str, bot_slug: str, path: str, data: bytes
    ) -> dict[str, Any]:
        relative_path = normalize_relative_path(path)
        if not isinstance(data, bytes):
            raise ComputerRuntimeError("二进制文件内容格式无效", 400)
        if len(data) > MAX_SHARED_TRANSFER_BYTES:
            raise ComputerRuntimeError("单个共享文件最大为 10 MiB", 413)
        with self._command_lock(case_id, bot_slug):
            row = self._require_row(session, case_id, bot_slug)
            if row.status != "running":
                raise ComputerConflict("Bot 电脑必须处于运行状态才能访问文件")
            return self._driver_for(row).write_file_bytes(row, relative_path, data)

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
                    return total, entries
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
if sys.argv[1] == "-":
    raw = sys.stdin.buffer.read(13981016 + 16385)
    if len(raw) > 13981016 + 16384: raise ValueError("共享文件操作超过 10 MiB 限制")
    p = json.loads(raw.decode("utf-8"))
else:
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
    entries = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        entries += len(dirs) + len(files)
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(base, d))]
        for name in files:
            item = os.path.join(base, name)
            try:
                if not os.path.islink(item):
                    total += os.path.getsize(item)
            except OSError: pass
    return total, entries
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
    elif op in {"read", "read_bytes"}:
        if not target.is_file() or target.is_symlink(): raise FileNotFoundError("文件不存在或不是普通文件")
        limit = 1048576 if op == "read" else 10485760
        if target.stat().st_size > limit: raise ValueError("单个文件超过大小限制")
        data = target.read_bytes()
        if len(data) > limit: raise ValueError("单个文件超过大小限制")
        file_info = {"path": rel, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if op == "read": file_info["content"] = data.decode("utf-8")
        else: file_info["content_b64"] = base64.b64encode(data).decode("ascii")
        result = {"file": file_info}
    elif op in {"write", "write_bytes"}:
        data = base64.b64decode(p.get("content_b64", ""), validate=True)
        limit = 1048576 if op == "write" else 10485760
        if len(data) > limit: raise ValueError("单个文件超过大小限制")
        if target.exists() and (not target.is_file() or target.is_symlink()): raise ValueError("只能覆盖普通文件")
        old = target.stat().st_size if target.exists() else 0
        used, entries = usage()
        missing_directories = 0
        parent = target.parent
        while parent != root and not parent.exists():
            missing_directories += 1
            parent = parent.parent
        added_entries = missing_directories + (0 if target.exists() else 1)
        if used - old + len(data) > 268435456 or entries + added_entries > 10000:
            raise ValueError("Bot 工作区容量或文件数已达到上限")
        target.parent.mkdir(parents=True, exist_ok=True)
        target = safe(rel)
        if target.exists() and (not target.is_file() or target.is_symlink()): raise ValueError("只能覆盖普通文件")
        tmp = target.with_name("." + target.name + "." + os.urandom(12).hex() + ".write.tmp")
        fd = None
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as stream:
                fd = None
                stream.write(data)
            os.replace(tmp, target)
        finally:
            if fd is not None: os.close(fd)
            try: tmp.unlink()
            except FileNotFoundError: pass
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
