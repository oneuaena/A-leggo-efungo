"""Structured model output is what gets stored. A failed or empty call does not draft."""

import asyncio
import json

import httpx
import pytest

from app.db import session as open_session
from app.llm_client import LLMClient, LLMError, LLMTurn, parse_completion
from app.models import AgentTask
from app.services.dossier import review_decision
from sqlmodel import select

from tests.fake_model import _task_kind, respond
from tests.harness import open_demo, running_app, use_real_llm, wait_status

pytestmark = pytest.mark.asyncio

MARKER = "ADOPT-MARKER-7f3a"


async def test_length_cutoff_and_reasoning_are_not_a_visible_answer():
    with pytest.raises(LLMError, match="finish_reason=length"):
        parse_completion(
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": None, "reasoning_content": "隐藏推理被花光了"},
                    }
                ]
            }
        )
    with pytest.raises(LLMError, match="空内容"):
        parse_completion(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "", "reasoning_content": "只有推理没有回答"},
                    }
                ]
            }
        )
    with pytest.raises(LLMError, match="finish_reason=length"):
        parse_completion(
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "content": "短内容十一",
                            "tool_calls": [
                                {
                                    "id": "call_cut",
                                    "type": "function",
                                    "function": {
                                        "name": "save_citation",
                                        "arguments": '{"kb_id":"labor-law-50","conclusion":"',
                                    },
                                }
                            ],
                        },
                    }
                ]
            }
        )
    with pytest.raises(LLMError, match="截断"):
        parse_completion(
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "content": "已检索",
                            "tool_calls": [
                                {
                                    "id": "call_cut",
                                    "type": "function",
                                    "function": {
                                        "name": "save_citation",
                                        "arguments": '{"kb_id":"labor-law-50","conclusion":"短"}',
                                    },
                                }
                            ],
                        },
                    }
                ]
            }
        )


async def test_whitespace_stop_is_a_failed_call_and_is_not_retried(monkeypatch):
    posts: list[dict] = []

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": " "},
                    }
                ]
            }

    class Client:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json, headers):
            del url, headers
            posts.append(json)
            return Response()

    for blank in (" ", "", " \n\t"):
        with pytest.raises(LLMError, match="空内容"):
            parse_completion(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": blank},
                        }
                    ]
                }
            )
    use_real_llm()
    monkeypatch.setattr("app.llm_client.httpx.AsyncClient", Client)
    monkeypatch.setenv("LLM_DISABLE_THINKING_MODE", "strict")
    monkeypatch.setenv("LLM_API_KEY", "unit-test-not-a-real-key")
    with pytest.raises(LLMError, match="空内容"):
        await LLMClient().complete_with_tools(
            [{"role": "system", "content": "结束时只返回一个 JSON 对象"}],
            temperature=0.1,
            max_tokens=4096,
            tools=None,
            tool_choice="none",
            response_format={"type": "json_object"},
        )
    assert len(posts) == 1
    assert posts[0]["response_format"] == {"type": "json_object"}
    assert "json_schema" not in posts[0]
    assert posts[0]["thinking"] == {"type": "disabled"}


async def test_http_400_is_not_retried(monkeypatch):
    posts: list[dict] = []

    class Response:
        status_code = 400
        text = "response_format json_schema is unsupported"

        def json(self):
            return {}

    class Client:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json, headers):
            del url, headers
            posts.append(json)
            return Response()

    use_real_llm()
    monkeypatch.setattr("app.llm_client.httpx.AsyncClient", Client)
    monkeypatch.setenv("LLM_DISABLE_THINKING_MODE", "strict")
    monkeypatch.setenv("LLM_API_KEY", "unit-test-not-a-real-key")
    with pytest.raises(LLMError, match="400"):
        await LLMClient().complete_with_tools(
            [{"role": "user", "content": "结束时只返回一个 JSON 对象"}],
            temperature=0.1,
            max_tokens=4096,
            tools=None,
            tool_choice="none",
            response_format={"type": "json_object"},
        )
    assert len(posts) == 1
    assert posts[0]["response_format"]["type"] == "json_object"
    assert posts[0]["thinking"] == {"type": "disabled"}
    assert posts[0]["reasoning_effort"] == "none"


async def test_structured_call_disables_thinking_and_drops_reasoning(monkeypatch):
    captured: dict = {}

    class Response:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": '{"passed": true}',
                            "reasoning_content": "隐藏推理不该进入用户信道",
                        },
                    }
                ]
            }

    class Client:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json, headers):
            del url, headers
            captured["payload"] = json
            return Response()

    use_real_llm()
    monkeypatch.setattr("app.llm_client.httpx.AsyncClient", Client)
    monkeypatch.setenv("LLM_DISABLE_THINKING_MODE", "strict")
    monkeypatch.setenv("LLM_API_KEY", "unit-test-not-a-real-key")
    turn = await LLMClient().complete_with_tools(
        [{"role": "user", "content": "返回 JSON"}],
        temperature=0.1,
        max_tokens=1200,
        tools=[{"type": "function", "function": {"name": "list_facts", "parameters": {}}}],
    )
    assert captured["payload"]["thinking"] == {"type": "disabled"}
    assert captured["payload"]["reasoning_effort"] == "none"
    assert captured["payload"]["max_tokens"] >= 1200
    assert turn.content == '{"passed": true}'
    assert "隐藏推理" not in (turn.content or "")


async def test_injected_review_decision_is_persisted_and_used(tmp_path):
    async def adopt(self, messages, **kwargs):
        del self
        if _task_kind(messages) == "review":
            return LLMTurn(
                content=json.dumps(
                    {"passed": True, "reasons": [MARKER], "gaps": []},
                    ensure_ascii=False,
                )
            )
        return respond(messages, kwargs.get("tools"))

    async with running_app(tmp_path / "adopt.db") as client:
        LLMClient.complete_with_tools = adopt
        case_id = await open_demo(client)
        detail = await wait_status(client, case_id, "approved")
        with open_session() as db:
            heuristic = review_decision(db, case_id)
            reviews = db.exec(
                select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.task_kind == "review")
            ).all()
            recorded = json.loads(max(reviews, key=lambda row: row.created_at).output_ref)
        assert heuristic["passed"] is False
        assert recorded["passed"] is True
        assert recorded["model_decided"] is True
        assert MARKER in recorded["reasons"]
        assert detail["deliverables_ready"] is True
        delivered = await client.get(f"/api/cases/{case_id}/deliverables")
        assert delivered.status_code == 200


async def _wait_proactive(client, case_id: str, needle: str) -> list[dict]:
    messages: list[dict] = []
    for _ in range(40):
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        hit = [item for item in messages if item.get("proactive") and needle in item["body"]]
        if hit:
            return hit
        await asyncio.sleep(0.1)
    raise AssertionError(messages)


async def test_invalid_schema_notifies_and_does_not_draft(tmp_path):
    async def invalid(self, messages, **kwargs):
        del self, messages, kwargs
        return LLMTurn(content="{}")

    async with running_app(tmp_path / "invalid-schema.db") as client:
        LLMClient.complete_with_tools = invalid
        case_id = await open_demo(client)
        notes = await _wait_proactive(client, case_id, "没有出具")
        assert notes
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["deliverables_ready"] is False
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


async def test_failed_model_call_notifies_and_does_not_draft(tmp_path):
    async def failed(self, messages, **kwargs):
        del self, messages, kwargs
        raise LLMError("上游超时")

    async with running_app(tmp_path / "call-failed.db") as client:
        LLMClient.complete_with_tools = failed
        case_id = await open_demo(client)
        notes = await _wait_proactive(client, case_id, "上游超时")
        assert notes[0]["proactive"] is True
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["model_status"]
        assert detail["model_status"][0]["stopped"] is True
        assert detail["deliverables_ready"] is False
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409


@pytest.mark.parametrize(
    ("url", "mode", "options"),
    [
        ("https://api.openai.com/v1", "auto", {}),
        ("https://api.deepseek.com.proxy.example/v1", "auto", {}),
        ("https://api.deepseek.com/v1", "auto", {"thinking": {"type": "disabled"}}),
        ("https://api.deepseek.com/v1", "off", {}),
        ("https://gateway.example/v1", "strict", {
            "thinking": {"type": "disabled"}, "reasoning_effort": "none",
        }),
    ],
)
async def test_thinking_options_for_completion_and_stream(monkeypatch, url, mode, options):
    requests = []
    client_type = httpx.AsyncClient

    def gateway(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if payload.get("stream"):
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"visible","reasoning_content":"hidden"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
            )
        return httpx.Response(200, json={"choices": [
            {"finish_reason": "stop", "message": {"content": "visible", "reasoning_content": "hidden"}}
        ]})

    use_real_llm()
    monkeypatch.setenv("LLM_API_KEY", "unit-test-not-a-real-key")
    monkeypatch.setenv("LLM_BASE_URL", url)
    monkeypatch.setenv("LLM_DISABLE_THINKING_MODE", mode)
    monkeypatch.setattr("app.llm_client.httpx.AsyncClient", lambda **kw: client_type(
        transport=httpx.MockTransport(gateway), **kw
    ))
    llm = LLMClient()
    messages = [{"role": "user", "content": "test"}]
    assert await llm.complete(messages, temperature=0.1, max_tokens=10) == "visible"
    assert [part async for part in llm.stream_chat(messages)] == ["visible"]
    assert len(requests) == 2
    for payload in requests:
        assert {key: payload[key] for key in ("thinking", "reasoning_effort") if key in payload} == options
