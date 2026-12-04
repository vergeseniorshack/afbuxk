# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from sirius.core.config import LlmProviderConfig

from .types import LlmResponse, ToolCall, Usage

# Billing/quota failure markers (matched against the lowercased error
# text). Retrying these is pointless: the window is days, not seconds.
_QUOTA_TERMS = frozenset(
    {
        "insufficient_quota",
        "insufficient quota",
        "billing",
        "credit",
        "quota",
        "usage limit",
        "usage_limit",
        "usagelimit",
        "monthly",
    }
)


def is_quota_error(exc: Exception) -> bool:
    """True when ``exc`` reports exhausted quota/billing (never retryable)."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status == 402:
        return True
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and status == 402:
        return True
    text = str(exc).lower()
    return any(term in text for term in _QUOTA_TERMS)


class OpenAILlmClient:
    """OpenAI-compatible chat client with provider-compliant headers.

    Every request identifies itself (``User-Agent``) and carries the
    routing headers the Zen console expects (``x-opencode-session`` for
    sticky routing/prompt-cache scoping, plus per-request
    ``x-opencode-request`` / client identity for metering). Retries stay
    bounded (max 6 attempts, 30s delay cap, retryable statuses only) and
    quota errors never retry: a monthly-limit 429 answered with a days-long
    Retry-After once parked whole scheduler ticks in ``asyncio.sleep``.
    """

    USER_AGENT = "sirius/2.1 (llm-tool-runtime; opencode-go)"
    CLIENT_ID = "sirius"

    MAX_ATTEMPTS = 6
    MAX_RETRY_DELAY_S = 30.0

    def __init__(
        self,
        config: LlmProviderConfig,
        client: Any | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ):
        self.config = config
        self._extra_headers = dict(extra_headers or {})
        self._owns_client = client is None
        self.last_usage: Usage | None = None
        if client is not None:
            self._client = client
        else:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=config.api_key,
                base_url=config.base_url,
                timeout=config.timeout_s,
                max_retries=0,
                default_headers=self._default_headers(),
            )

    def _default_headers(self) -> dict[str, str]:
        headers = {"User-Agent": self.USER_AGENT}
        headers.update(self._extra_headers)
        return headers

    @staticmethod
    def _field(value: Any, name: str, default: Any = None) -> Any:
        if isinstance(value, Mapping):
            return value.get(name, default)
        return getattr(value, name, default)

    @classmethod
    def _is_retryable(cls, exc: Exception) -> bool:
        if cls._is_timeout(exc):
            return True
        if is_quota_error(exc):
            # Billing/monthly-limit failures never clear by waiting out a
            # backoff inside this provider; fail fast for failover.
            return False
        status = cls._field(exc, "status_code")
        if isinstance(status, int) and (
            status in {408, 409, 429} or 500 <= status < 600
        ):
            return True
        response = cls._field(exc, "response")
        status = cls._field(response, "status_code")
        return isinstance(status, int) and (
            status in {408, 409, 429} or 500 <= status < 600
        )

    @classmethod
    def _retry_after(cls, exc: Exception) -> float | None:
        response = cls._field(exc, "response")
        headers = cls._field(response, "headers")
        if not isinstance(headers, Mapping):
            return None
        value = headers.get("retry-after") or headers.get("Retry-After")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return None
        try:
            delay = float(value)
        except (TypeError, ValueError):
            return None
        return delay if delay >= 0 else None

    @classmethod
    def _extract_cached_tokens(cls, usage: Any, prompt_tokens: int) -> int:
        # OpenAI Chat: prompt_tokens_details.cached_tokens
        details = cls._field(usage, "prompt_tokens_details")
        if details is not None:
            cached = cls._field(details, "cached_tokens")
            if isinstance(cached, int) and cached >= 0:
                return cached
        # DeepSeek / generic OpenAI-compatible
        for key in (
            "cached_tokens",
            "prompt_cache_hit_tokens",
            "cache_read_input_tokens",
            "cached_prompt_tokens",
        ):
            value = cls._field(usage, key)
            if isinstance(value, int) and value >= 0:
                return value
            # nested details fallback (e.g. input_tokens_details.cached_tokens)
            nested = cls._field(usage, "input_tokens_details")
            if nested is not None:
                nested_val = cls._field(nested, key)
                if isinstance(nested_val, int) and nested_val >= 0:
                    return nested_val
        # Anthropic style: cache_read_input_tokens
        anthropic_cached = cls._field(usage, "cache_read_input_tokens")
        if isinstance(anthropic_cached, int) and anthropic_cached >= 0:
            return anthropic_cached
        return 0

    async def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] = "auto",
        prompt_cache_key: str | None = None,
        session_id: str | None = None,
    ) -> LlmResponse:
        if self.config.protocol == "responses":
            return await self._generate_responses(
                messages,
                tools=tools,
                tool_choice=tool_choice,
                prompt_cache_key=prompt_cache_key,
                session_id=session_id,
            )
        return await self._generate_chat(
            messages,
            tools=tools,
            tool_choice=tool_choice,
            prompt_cache_key=prompt_cache_key,
            session_id=session_id,
        )

    def _request_headers(self, session: str | None) -> dict[str, str]:
        headers = self._default_headers()
        if session:
            headers["x-opencode-session"] = session
        headers["x-opencode-request"] = uuid4().hex
        headers["x-opencode-client"] = self.CLIENT_ID
        return headers

    async def _call_with_retry(self, call: Any) -> Any:
        # Disable SDK retries above and keep one bounded policy here.
        # Transient rate limits wait out (capped) Retry-After and keep
        # trying; quota errors raise at once (see _is_retryable); hard
        # failures (timeouts) surface quickly for failover.
        for attempt in range(self.MAX_ATTEMPTS):
            try:
                return await call()
            except Exception as exc:
                if attempt == self.MAX_ATTEMPTS - 1 or not self._is_retryable(exc):
                    raise
                if self._is_timeout(exc):
                    # The upstream is stuck; backing off inside this provider
                    # only burns wall time before failover can kick in.
                    raise
                delay = self._retry_after(exc)
                if delay is None:
                    delay = 2.0 * (2**attempt)
                await asyncio.sleep(min(delay, self.MAX_RETRY_DELAY_S))
        raise AssertionError("unreachable")

    @staticmethod
    def _is_timeout(exc: Exception) -> bool:
        if isinstance(exc, (TimeoutError, ConnectionError, asyncio.TimeoutError)):
            return True
        try:
            from openai import APIConnectionError, APITimeoutError

            return isinstance(exc, (APITimeoutError, APIConnectionError))
        except ImportError:
            return False

    async def _generate_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] = "auto",
        prompt_cache_key: str | None = None,
        session_id: str | None = None,
    ) -> LlmResponse:
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
        }
        if self.config.temperature is not None:
            kwargs["temperature"] = self.config.temperature
        if self.config.max_tokens is not None:
            kwargs["max_tokens"] = self.config.max_tokens
        if prompt_cache_key:
            # Compatible providers use explicit cache scoping; unknown
            # extra_body keys are ignored safely by the SDK.
            kwargs["extra_body"] = {"prompt_cache_key": prompt_cache_key}
        kwargs["extra_headers"] = self._request_headers(session_id or prompt_cache_key)
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
        resp = await self._call_with_retry(
            lambda: self._client.chat.completions.create(**kwargs)
        )
        choices = self._field(resp, "choices", [])
        if not choices:
            raise ValueError("LLM response contains no choices")
        choice = choices[0]
        msg = self._field(choice, "message")
        if msg is None:
            raise ValueError("LLM response choice contains no message")
        tool_calls: list[ToolCall] = []
        for tc in self._field(msg, "tool_calls", []) or []:
            fn = self._field(tc, "function", tc)
            call_id = self._field(tc, "id")
            name = self._field(fn, "name")
            arguments = self._field(fn, "arguments", "{}") or "{}"
            if not isinstance(call_id, str) or not call_id:
                raise ValueError("LLM tool call has no id")
            if not isinstance(name, str) or not name:
                raise ValueError("LLM tool call has no function name")
            if isinstance(arguments, Mapping):
                arguments = json.dumps(arguments, ensure_ascii=False)
            if not isinstance(arguments, str):
                raise ValueError("LLM tool call arguments must be JSON")
            try:
                parsed_arguments = json.loads(arguments)
            except json.JSONDecodeError as exc:
                raise ValueError("LLM tool call arguments are invalid JSON") from exc
            if not isinstance(parsed_arguments, dict):
                raise ValueError("LLM tool call arguments must be a JSON object")
            tool_calls.append(
                ToolCall(
                    id=call_id,
                    name=name,
                    arguments=arguments,
                )
            )
        usage = None
        raw_usage = self._field(resp, "usage")
        if raw_usage:
            u = raw_usage
            prompt_tokens = self._field(u, "prompt_tokens", 0) or 0
            completion_tokens = self._field(u, "completion_tokens", 0) or 0
            total_tokens = self._field(u, "total_tokens", 0) or 0
            cached_tokens = self._extract_cached_tokens(u, prompt_tokens)
            # guard against provider returning inconsistent totals
            if cached_tokens > prompt_tokens:
                cached_tokens = prompt_tokens
            usage = Usage(
                prompt_tokens=prompt_tokens,
                cached_prompt_tokens=cached_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens or prompt_tokens + completion_tokens,
            )
        self.last_usage = usage
        return LlmResponse(
            content=self._field(msg, "content"),
            tool_calls=tool_calls,
            finish_reason=self._field(choice, "finish_reason"),
            usage=usage,
        )

    async def _generate_responses(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] = "auto",
        prompt_cache_key: str | None = None,
        session_id: str | None = None,
    ) -> LlmResponse:
        """Stateless Responses API call (full input replayed every turn)."""
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "input": _to_responses_input(messages),
            "store": False,
        }
        if self.config.temperature is not None:
            kwargs["temperature"] = self.config.temperature
        if self.config.max_tokens is not None:
            kwargs["max_output_tokens"] = self.config.max_tokens
        if prompt_cache_key:
            kwargs["extra_body"] = {"prompt_cache_key": prompt_cache_key}
        kwargs["extra_headers"] = self._request_headers(session_id or prompt_cache_key)
        if tools:
            kwargs["tools"] = _to_responses_tools(tools)
            kwargs["tool_choice"] = tool_choice
        resp = await self._call_with_retry(
            lambda: self._client.responses.create(**kwargs)
        )
        content_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for item in self._field(resp, "output", []) or []:
            item_type = self._field(item, "type")
            if item_type == "message":
                for block in self._field(item, "content", []) or []:
                    if self._field(block, "type") == "output_text":
                        text = self._field(block, "text")
                        if isinstance(text, str) and text:
                            content_parts.append(text)
            elif item_type == "function_call":
                call_id = self._field(item, "call_id")
                name = self._field(item, "name")
                arguments = self._field(item, "arguments", "{}") or "{}"
                if not isinstance(call_id, str) or not call_id:
                    raise ValueError("LLM tool call has no id")
                if not isinstance(name, str) or not name:
                    raise ValueError("LLM tool call has no function name")
                if not isinstance(arguments, str):
                    raise ValueError("LLM tool call arguments must be JSON")
                try:
                    parsed = json.loads(arguments)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "LLM tool call arguments are invalid JSON"
                    ) from exc
                if not isinstance(parsed, dict):
                    raise ValueError("LLM tool call arguments must be a JSON object")
                tool_calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
        usage = None
        raw_usage = self._field(resp, "usage")
        if raw_usage:
            prompt_tokens = self._field(raw_usage, "input_tokens", 0) or 0
            completion_tokens = self._field(raw_usage, "output_tokens", 0) or 0
            total_tokens = self._field(raw_usage, "total_tokens", 0) or 0
            usage = Usage(
                prompt_tokens=prompt_tokens,
                cached_prompt_tokens=0,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens or prompt_tokens + completion_tokens,
            )
        self.last_usage = usage
        return LlmResponse(
            content="".join(content_parts) or None,
            tool_calls=tool_calls,
            finish_reason=self._field(resp, "status"),
            usage=usage,
        )

    async def close(self) -> None:
        """Close the underlying HTTP client when this adapter owns it."""

        if not self._owns_client:
            return
        close = getattr(self._client, "close", None)
        if not callable(close):
            close = getattr(self._client, "aclose", None)
        if callable(close):
            result = close()
            if inspect.isawaitable(result):
                await result

    async def __aenter__(self) -> "OpenAILlmClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()


def _to_responses_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert chat history to Responses input items (stateless replay)."""
    out: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role in ("system", "user"):
            content = message.get("content")
            if isinstance(content, str) and content:
                out.append({"role": role, "content": content})
        elif role == "assistant":
            content = message.get("content")
            if isinstance(content, str) and content:
                out.append({"role": "assistant", "content": content})
            for call in message.get("tool_calls") or []:
                fn = call.get("function", {}) if isinstance(call, dict) else {}
                out.append(
                    {
                        "type": "function_call",
                        "call_id": call.get("id") if isinstance(call, dict) else None,
                        "name": fn.get("name") if isinstance(fn, dict) else None,
                        "arguments": fn.get("arguments", "{}")
                        if isinstance(fn, dict)
                        else "{}",
                    }
                )
        elif role == "tool":
            out.append(
                {
                    "type": "function_call_output",
                    "call_id": message.get("tool_call_id"),
                    "output": message.get("content", ""),
                }
            )
    return out


def _to_responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert chat function specs to Responses function tools."""
    out: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool.get("function", tool)
        if not isinstance(fn, dict) or fn.get("name") is None:
            continue
        out.append(
            {
                "type": "function",
                "name": fn["name"],
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {"type": "object"}),
            }
        )
    return out
