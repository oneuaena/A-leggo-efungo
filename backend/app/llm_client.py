"""OpenAI-compatible chat client. No mock responses live in this module."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from app.config import get_settings


class LLMError(Exception):
    """The upstream model call failed or was refused."""


class LLMNotConfiguredError(LLMError):
    """LLM_API_KEY is empty. Callers must surface this; they must not invent a reply."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class LLMTurn:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMClient:
    def __init__(self) -> None:
        settings = get_settings()
        self.api_key = settings.llm_api_key.strip()
        self.base_url = settings.llm_base_url.rstrip("/")
        self.model = settings.llm_model
        self.thinking_mode = settings.llm_disable_thinking_mode

    def _thinking_options(self) -> dict:
        if self.thinking_mode == "strict":
            return {"thinking": {"type": "disabled"}, "reasoning_effort": "none"}
        if self.thinking_mode == "auto" and urlsplit(self.base_url).hostname == "api.deepseek.com":
            return {"thinking": {"type": "disabled"}}
        return {}

    async def complete(
        self,
        messages: list[dict],
        *,
        temperature: float,
        max_tokens: int,
        model: str | None = None,
        tools: list[dict] | None = None,
    ) -> str:
        turn = await self.complete_with_tools(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            model=model,
            tools=tools,
        )
        if not turn.content:
            raise LLMError("模型没有返回文本内容")
        return turn.content

    async def complete_with_tools(
        self,
        messages: list[dict],
        *,
        temperature: float,
        max_tokens: int,
        model: str | None = None,
        tools: list[dict] | None = None,
        tool_choice: str | None = None,
        response_format: dict | None = None,
    ) -> LLMTurn:
        if not self.api_key:
            raise LLMNotConfiguredError("需要配置 API：未设置 LLM_API_KEY，本步已停止")
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            **self._thinking_options(),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if response_format:
            payload["response_format"] = response_format
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"
        try:
            response = await _post_chat(url, payload, headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"模型接口不可达：{exc}") from exc
        if response.status_code >= 400:
            # Do not strip thinking, response_format, or any other field and retry.
            detail = response.text[:500]
            raise LLMError(f"模型接口返回 {response.status_code}：{detail}")
        return parse_completion(response.json())

    async def stream_chat(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1400,
        model: str | None = None,
    ) -> AsyncIterator[str]:
        """Stream visible text from an OpenAI-compatible chat completion.

        Hidden reasoning fields are deliberately ignored. A failed or truncated
        upstream response raises instead of silently returning a fabricated
        fallback answer.
        """
        if not self.api_key:
            raise LLMNotConfiguredError("需要配置 API：未设置 LLM_API_KEY，本步已停止")
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            **self._thinking_options(),
            "stream": True,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        url = f"{self.base_url}/chat/completions"
        emitted = False
        normal_finish = False
        done_marker = False
        try:
            async with httpx.AsyncClient(timeout=90) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as response:
                    if response.status_code >= 400:
                        detail = (await response.aread()).decode("utf-8", "replace")[:500]
                        raise LLMError(f"模型接口返回 {response.status_code}：{detail}")
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            done_marker = True
                            break
                        if not data:
                            continue
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError as exc:
                            raise LLMError("模型流返回了无效的 SSE JSON") from exc
                        choices = event.get("choices") or []
                        if not choices:
                            continue
                        choice = choices[0]
                        finish_reason = choice.get("finish_reason")
                        if finish_reason == "length":
                            raise LLMError("模型输出被 max_tokens 截断（finish_reason=length）")
                        if finish_reason is not None:
                            if finish_reason != "stop":
                                raise LLMError(f"模型流未以正常状态结束：{finish_reason}")
                            normal_finish = True
                        delta = choice.get("delta") or {}
                        # reasoning_content / reasoning / thinking are never exposed.
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            emitted = True
                            yield text
        except httpx.HTTPError as exc:
            raise LLMError(f"模型接口不可达：{exc}") from exc
        if not normal_finish or not done_marker:
            raise LLMError("模型流未正常结束，回复可能不完整，未保存")
        if not emitted:
            raise LLMError("模型返回空内容")


async def _post_chat(url: str, payload: dict, headers: dict) -> httpx.Response:
    async with httpx.AsyncClient(timeout=90) as client:
        return await client.post(url, json=payload, headers=headers)


def parse_completion(data: dict) -> LLMTurn:
    """Read the visible message only. reasoning_content is discarded."""
    try:
        choice = data["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("模型响应缺少 choices[0].message") from exc
    finish_reason = choice.get("finish_reason")
    content = message.get("content")
    # DeepSeek JSON mode can replace unrecognized output with one space (U+0020)
    # while finish_reason is still "stop". That is an empty answer, not a success,
    # and the same request is not retried.
    if isinstance(content, str):
        content = content.strip() or None
    else:
        content = None
    raw_calls = message.get("tool_calls") or []
    if finish_reason == "length" and raw_calls:
        raise LLMError("工具参数被 max_tokens 截断（finish_reason=length），未执行不完整的工具调用")
    tool_calls: list[ToolCall] = []
    for raw in raw_calls:
        function = raw.get("function") or {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError as exc:
                raise LLMError(f"工具参数不是合法 JSON：{function.get('name')}") from exc
        if not isinstance(arguments, dict):
            raise LLMError(f"工具参数不是对象：{function.get('name')}")
        tool_calls.append(
            ToolCall(
                id=str(raw.get("id") or ""),
                name=str(function.get("name") or ""),
                arguments=arguments,
            )
        )
    if finish_reason == "length" and not content:
        raise LLMError("模型在可见回答之前用尽了 max_tokens（finish_reason=length）")
    if finish_reason == "length":
        raise LLMError("模型输出被 max_tokens 截断（finish_reason=length）")
    if not tool_calls and content is None:
        raise LLMError("模型返回空内容")
    return LLMTurn(content=content, tool_calls=tool_calls)
