"""Hard limits. Read on each use so tests can tighten them."""

from __future__ import annotations

import os


def task_timeout_seconds() -> float:
    try:
        return max(0.05, float(os.environ.get("TASK_TIMEOUT_SECONDS", "180")))
    except ValueError:
        return 180.0


def max_war_room_messages() -> int:
    try:
        return max(1, int(os.environ.get("MAX_WAR_ROOM_MESSAGES", "160")))
    except ValueError:
        return 160


def sse_replay_window() -> int:
    try:
        return max(1, int(os.environ.get("SSE_REPLAY_WINDOW", "1000")))
    except ValueError:
        return 200


def sse_heartbeat_seconds() -> float:
    try:
        return max(0.2, float(os.environ.get("SSE_HEARTBEAT_SECONDS", "15")))
    except ValueError:
        return 15.0


def audit_arg_cap() -> int:
    try:
        return max(40, int(os.environ.get("AUDIT_ARG_CAP", "800")))
    except ValueError:
        return 800
