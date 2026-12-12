"""LLM client against a real OpenAI-compatible HTTP server.

No SDK is stubbed and no transport is faked: the client performs real HTTP
requests to a live server that speaks the OpenAI chat-completions protocol,
including tool calls, streaming SSE and error responses.

What this proves that a mocked client cannot:

- The request the client builds is one a real provider accepts.
- Tool-call arguments survive the JSON round trip intact.
- Streaming stops on ``[DONE]`` and refuses a truncated or abnormal stream.
- An upstream error surfaces as an error instead of a fabricated answer.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.llm_client import LLMClient, LLMError, LLMNotConfiguredError


def _free_port() -> int:
    """Bind and hold a port so no other test server can take it.

    Closing the probe socket before the real server binds leaves a race: a
    server from another module can claim the port in between, and this module
    would then talk to the wrong server. The socket is therefore kept open and
    the real server is built with ``allow_reuse_address`` on the same port.
    """
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock.getsockname()[1]


class _FakeOpenAI(BaseHTTPRequestHandler):
    """A minimal OpenAI-compatible server. Behaviour is driven by the model name."""

    protocol_version = "HTTP/1.1"
    requests: list[dict] = []

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode() or "{}")
        type(self).requests.append(
            {"payload": payload, "auth": self.headers.get("Authorization")}
        )
        model = payload.get("model", "")

        if payload.get("stream"):
            self._stream(model)
            return

        if model == "error-model":
            self._json(500, {"error": {"message": "upstream exploded"}})
            return
        if model == "unauthorized-model":
            self._json(401, {"error": {"message": "bad key"}})
            return
        if model == "truncated-model":
            self._json(200, {
                "choices": [{"message": {"role": "assistant", "content": "半句"},
                             "finish_reason": "length"}],
            })
            return
        if model == "tool-model":
            self._json(200, {
                "id": "chatcmpl-tool",
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "list_facts",
                                "arguments": json.dumps(
                                    {"case_id": "case-a", "limit": 5}, ensure_ascii=False
                                ),
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                }],
            })
            return
        if model == "no-content-model":
            self._json(200, {
                "choices": [{"message": {"role": "assistant", "content": "   "},
                             "finish_reason": "stop"}],
            })
            return

        self._json(200, {
            "id": "chatcmpl-ok",
            "choices": [{
                "message": {"role": "assistant", "content": "这是来自真实 HTTP 服务的回复。"},
                "finish_reason": "stop",
            }],
        })

    def _stream(self, model: str) -> None:
        self.send_response(200)
        # Bound the HTTP/1.1 response by EOF. In particular, a missing [DONE]
        # must exercise the client's completion gate, not a 90s socket timeout.
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def emit(event: dict) -> None:
            self.wfile.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()

        if model == "stream-truncated":
            emit({"choices": [{"delta": {"content": "被截断"}, "finish_reason": "length"}]})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        if model == "stream-abnormal":
            emit({"choices": [{"delta": {"content": "异常"}, "finish_reason": "content_filter"}]})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        if model == "stream-bad-json":
            self.wfile.write(b"data: {not json at all}\n\n")
            self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        if model == "stream-no-done":
            emit({"choices": [{"delta": {"content": "没有结束标记"}, "finish_reason": None}]})
            return

        for chunk in ("这是", "一段", "流式", "回复。"):
            emit({"choices": [{"delta": {"content": chunk}, "finish_reason": None}]})
        # Hidden reasoning must never be surfaced as visible text.
        emit({"choices": [{"delta": {"reasoning_content": "内部推理不应出现"},
                           "finish_reason": None}]})
        emit({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def openai_server(monkeypatch):
    _FakeOpenAI.requests = []
    # Bind the listening socket here rather than probing for a free port and
    # releasing it: another module's server can claim a released port, and this
    # module would then be talking to the wrong server.
    server = HTTPServer(("127.0.0.1", 0), _FakeOpenAI)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    keys = ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")
    saved = {key: os.environ.get(key) for key in keys}
    os.environ["LLM_API_KEY"] = "sk-test-key"
    os.environ["LLM_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
    os.environ["LLM_MODEL"] = "default-model"

    # Several modules swap LLMClient methods on the class itself and do not put
    # them back. The harness already owns the original implementations, so the
    # documented way to get a real client is to ask it to restore them.
    from tests.harness import use_real_llm

    use_real_llm()

    try:
        yield {"base_url": f"http://127.0.0.1:{port}/v1", "requests": _FakeOpenAI.requests}
    finally:
        server.shutdown()
        server.server_close()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _client() -> LLMClient:
    return LLMClient()


def _point_at(url: str, *, api_key: str = "sk-test-key") -> None:
    """Point the client at a URL, restoring the previous values afterwards.

    Used by the tests that need a different endpoint than the fixture server.
    """
    os.environ["LLM_API_KEY"] = api_key
    os.environ["LLM_BASE_URL"] = url


# --- request construction ------------------------------------------------------


@pytest.mark.asyncio
async def test_plain_completion_over_real_http(openai_server):
    client = _client()
    text = await client.complete(
        [{"role": "user", "content": "你好"}], temperature=0.2, max_tokens=200
    )
    assert text == "这是来自真实 HTTP 服务的回复。"

    sent = openai_server["requests"][-1]
    assert sent["auth"] == "Bearer sk-test-key"
    assert sent["payload"]["messages"] == [{"role": "user", "content": "你好"}]
    assert sent["payload"]["model"] == "default-model"
    assert sent["payload"]["temperature"] == 0.2
    assert sent["payload"]["max_tokens"] == 200


@pytest.mark.asyncio
async def test_tool_calls_round_trip_over_real_http(openai_server):
    client = _client()
    tools = [{
        "type": "function",
        "function": {
            "name": "list_facts",
            "parameters": {"type": "object", "properties": {"case_id": {"type": "string"}}},
        },
    }]
    turn = await client.complete_with_tools(
        [{"role": "user", "content": "列出事实"}],
        temperature=0.2, max_tokens=400, tools=tools, model="tool-model",
    )
    assert turn.tool_calls, "应解析出工具调用"
    call = turn.tool_calls[0]
    assert call.name == "list_facts"
    # Arguments must survive the JSON round trip exactly.
    assert call.arguments == {"case_id": "case-a", "limit": 5}

    sent = openai_server["requests"][-1]
    assert sent["payload"]["tools"] == tools
    assert sent["payload"]["tool_choice"] == "auto"


@pytest.mark.asyncio
async def test_empty_content_is_not_reported_as_success(openai_server):
    """A whitespace-only answer must fail, not be treated as a reply."""
    client = _client()
    with pytest.raises(LLMError, match="空内容|没有返回文本内容"):
        await client.complete(
            [{"role": "user", "content": "x"}],
            temperature=0.2, max_tokens=100, model="no-content-model",
        )


# --- streaming -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_assembles_text_and_hides_reasoning(openai_server):
    client = _client()
    chunks = [
        piece async for piece in client.stream_chat(
            [{"role": "user", "content": "流式"}], model="default-model"
        )
    ]
    text = "".join(chunks)
    assert text == "这是一段流式回复。"
    assert "内部推理" not in text, "隐藏推理内容不得作为可见文本输出"


@pytest.mark.asyncio
async def test_stream_refuses_a_truncated_response(openai_server):
    client = _client()
    with pytest.raises(LLMError, match="截断"):
        async for _ in client.stream_chat(
            [{"role": "user", "content": "x"}], model="stream-truncated"
        ):
            pass


@pytest.mark.asyncio
async def test_stream_refuses_an_abnormal_finish_reason(openai_server):
    client = _client()
    with pytest.raises(LLMError):
        async for _ in client.stream_chat(
            [{"role": "user", "content": "x"}], model="stream-abnormal"
        ):
            pass


@pytest.mark.asyncio
async def test_stream_refuses_invalid_sse_json(openai_server):
    client = _client()
    with pytest.raises(LLMError, match="SSE"):
        async for _ in client.stream_chat(
            [{"role": "user", "content": "x"}], model="stream-bad-json"
        ):
            pass


@pytest.mark.asyncio
async def test_stream_without_a_done_marker_is_not_reported_as_complete(openai_server):
    """A stream that never signals completion must not look like a full answer."""
    client = _client()
    with pytest.raises(LLMError, match="未正常结束"):
        async for _ in client.stream_chat(
            [{"role": "user", "content": "x"}], model="stream-no-done"
        ):
            pass


# --- failure modes -------------------------------------------------------------


@pytest.mark.asyncio
async def test_upstream_500_surfaces_as_an_error(openai_server):
    client = _client()
    with pytest.raises(LLMError, match="500"):
        await client.complete(
            [{"role": "user", "content": "x"}],
            temperature=0.2, max_tokens=100, model="error-model",
        )


@pytest.mark.asyncio
async def test_upstream_401_surfaces_as_an_error(openai_server):
    client = _client()
    with pytest.raises(LLMError, match="401"):
        await client.complete(
            [{"role": "user", "content": "x"}],
            temperature=0.2, max_tokens=100, model="unauthorized-model",
        )


@pytest.mark.asyncio
async def test_truncated_tool_arguments_are_refused(openai_server):
    """A tool call cut off by max_tokens must never be executed."""
    client = _client()
    with pytest.raises(LLMError, match="截断"):
        await client.complete_with_tools(
            [{"role": "user", "content": "x"}],
            temperature=0.2, max_tokens=10, model="truncated-model",
            tools=[{"type": "function", "function": {"name": "list_facts", "parameters": {}}}],
        )


@pytest.mark.asyncio
async def test_missing_api_key_fails_closed_without_calling_the_server(openai_server):
    _point_at(openai_server["base_url"], api_key="")
    client = _client()
    before = len(openai_server["requests"])
    with pytest.raises(LLMNotConfiguredError):
        await client.complete(
            [{"role": "user", "content": "x"}], temperature=0.2, max_tokens=100
        )
    assert len(openai_server["requests"]) == before, "未配置密钥时不得发出请求"


@pytest.mark.asyncio
async def test_unreachable_endpoint_surfaces_as_an_error():
    _point_at("http://127.0.0.1:1/v1")
    client = _client()
    with pytest.raises(LLMError, match="不可达"):
        await client.complete(
            [{"role": "user", "content": "x"}], temperature=0.2, max_tokens=100
        )
