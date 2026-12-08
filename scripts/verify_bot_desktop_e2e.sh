#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root/backend"

python_bin="${ALEGGO_BACKEND_PYTHON:-.venv/bin/python}"
if [[ ! -x "$python_bin" ]]; then
  printf '%s\n' 'Backend Python environment is not installed.' >&2
  exit 1
fi
"$python_bin" - <<'PY'
import io
from uuid import uuid4

from PIL import Image
from app.models_computers import BotComputer
from app.services.bot_computer_runtime import DockerDriver, DEFAULT_IMAGE, EGRESS_PROXY, identity_digest

driver = DockerDriver(image=DEFAULT_IMAGE)
available, reason = driver.availability()
if not available:
    raise SystemExit(f"rootless Docker required: {reason}")
case_id = f"desktop-verification-{uuid4().hex}"
scope = identity_digest(case_id, "research")[:24]
row = BotComputer(
    id=case_id, case_id=case_id, bot_slug="research", driver="docker",
    status="starting", generation=1, image=DEFAULT_IMAGE,
    container_name=f"leggo-bot-{scope}-g1", volume_name=f"leggo-workspace-{scope}-g1",
)

try:
    print("Building the pinned image and waiting for the scoped CUA socket", flush=True)
    driver.start(row)
    screenshot = driver.desktop_screenshot(row)
    with Image.open(io.BytesIO(screenshot)) as image:
        assert image.format == "PNG"
        image.verify()
    driver.desktop_call(row, "click", {"x": 200, "y": 150, "mouse_button": "left", "click_count": 1})
    driver.desktop_call(row, "type_text", {"text": "A-leggo desktop verification"})
    print("PNG, click, and text input verified", flush=True)

    for target in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.0.1", "169.254.169.254", "[fc00::1]", "[fe80::1]"):
        check = driver._run(
            "exec", row.container_name, "curl", "--silent", "--max-time", "6", "--noproxy", "",
            "--proxy", EGRESS_PROXY, "--output", "/dev/null", "--write-out", "%{http_code}",
            f"http://{target}/", timeout_seconds=8,
        )
        assert check.exit_code == 0 and check.stdout.strip() == "403", f"expected a proxy block for {target}"
    direct = driver._run(
        "exec", row.container_name, "curl", "--silent", "--max-time", "6", "--noproxy", "*",
        "--output", "/dev/null", "http://1.1.1.1/", timeout_seconds=8,
    )
    assert direct.exit_code != 0, "desktop can bypass its egress proxy"
    public = driver._run(
        "exec", row.container_name, "curl", "--silent", "--fail", "--max-time", "12",
        "--noproxy", "", "--proxy", EGRESS_PROXY, "--output", "/dev/null", "https://example.com/",
        timeout_seconds=15,
    )
    assert public.exit_code == 0, "public HTTPS via the egress proxy is not reachable"
    print("Private ranges and direct routes blocked; public HTTPS succeeded", flush=True)
finally:
    driver.destroy(row)
    print("Scoped desktop, proxy, volume and network cleaned up", flush=True)
PY
