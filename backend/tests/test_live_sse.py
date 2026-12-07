"""A sync route must push the committed event to an already-open SSE connection.

httpx's ASGI transport buffers the whole body, so this test speaks ASGI directly
and leaves the stream open while POST /bots runs.
"""

import asyncio

import pytest

from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def test_sync_bot_create_reaches_open_sse_client(tmp_path):
    async with running_app(tmp_path / "live-sse.db") as client:
        created = await client.post("/api/cases", json={"title": "实时推送", "summary": ""})
        case_id = created.json()["id"]
        app = client._transport.app
        body = bytearray()
        disconnect = asyncio.Event()
        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                body.extend(message.get("body") or b"")

        path = f"/api/cases/{case_id}/stream"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 123),
            "server": ("testserver", 80),
            "root_path": "",
        }
        stream_task = asyncio.create_task(app(scope, receive, send))

        async def wait_for(needle: str) -> None:
            encoded = needle.encode()
            for _ in range(50):
                if encoded in body:
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(body.decode("utf-8", errors="replace")[:800])

        try:
            await wait_for("case-event")
            assert "材料核对员".encode() not in body
            posted = await client.post(
                f"/api/cases/{case_id}/bots",
                json={
                    "name": "材料核对员",
                    "role": "核对材料",
                    "mandate": "这条创建应当立刻出现在已连接的事件流里。",
                    "tool_allowlist": ["list_facts"],
                },
            )
            assert posted.status_code == 200, posted.text
            await wait_for("材料核对员")
        finally:
            disconnect.set()
            stream_task.cancel()
            try:
                await stream_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        assert "材料核对员".encode() in body
        assert b"id: " in body
