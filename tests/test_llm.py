# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for llm.client / failover / budget (Fake OpenAI, no network)."""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from sirius.core.config import LlmProviderConfig
from sirius.llm.budget import BudgetCounter, estimate_cost_usd
from sirius.llm.client import OpenAILlmClient
from sirius.llm.failover import FailoverLlmClient, LlmFailoverError


class FakeApiError(Exception):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def _provider(name: str = "primary") -> LlmProviderConfig:
    return LlmProviderConfig(name=name, model="gpt-4o-mini", api_key="sk")


def _message(
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(content=content, tool_calls=tool_calls or [])


def _response(
    message: SimpleNamespace, usage: SimpleNamespace | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=usage,
    )


class FakeCompletions:
    def __init__(self, script: list[object]) -> None:
        self._script = list(script)
        self.calls = 0
        self.last_kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        self.last_kwargs = kwargs
        action = self._script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action


class FakeResponses:
    def __init__(self, script: list[object]) -> None:
        self._script = list(script)
        self.calls = 0
        self.last_kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        self.last_kwargs = kwargs
        action = self._script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action


class FakeOpenAI:
    def __init__(self, script: list[object]) -> None:
        self.chat = SimpleNamespace(completions=FakeCompletions(script))
        self.responses = FakeResponses([])

    def with_responses(self, script: list[object]) -> FakeOpenAI:
        self.responses = FakeResponses(script)
        return self


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


@pytest.mark.asyncio
async def test_generate_parses_tool_call_and_usage() -> None:
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        prompt_tokens_details=SimpleNamespace(cached_tokens=40),
    )
    fake = FakeOpenAI(
        [_response(_message(None, [_tool_call("1", "get_klines", {"s": 1})]), usage)]
    )
    client = OpenAILlmClient(_provider(), client=fake)
    resp = await client.generate([{"role": "user", "content": "hi"}])
    assert resp.tool_calls[0].name == "get_klines"
    assert resp.usage is not None
    assert resp.usage.cached_prompt_tokens == 40
    assert resp.usage.total_tokens == 120


@pytest.mark.asyncio
async def test_generate_forwards_max_tokens() -> None:
    from sirius.core.config import LlmProviderConfig

    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    fake = FakeOpenAI([_response(_message("hi"), usage)])
    provider = LlmProviderConfig(
        name="primary", model="m", api_key="sk", max_tokens=1024
    )
    await OpenAILlmClient(provider, client=fake).generate([])
    assert fake.chat.completions.last_kwargs["max_tokens"] == 1024


@pytest.mark.asyncio
async def test_generate_sends_provider_headers() -> None:
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    fake = FakeOpenAI([_response(_message("hi"), usage)])
    client = OpenAILlmClient(_provider(), client=fake)
    await client.generate([], prompt_cache_key="sirius:scan:abc")
    headers = fake.chat.completions.last_kwargs["extra_headers"]
    assert headers["User-Agent"].startswith("sirius/")
    assert headers["x-opencode-session"] == "sirius:scan:abc"
    assert len(headers["x-opencode-request"]) == 32
    assert headers["x-opencode-client"] == "sirius"


@pytest.mark.asyncio
async def test_failover_forwards_session_id() -> None:
    seen: dict[str, Any] = {}

    class RecordingLlm:
        async def generate(self, *args: Any, **kwargs: Any) -> Any:
            seen.update(kwargs)
            return SimpleNamespace(content="ok", tool_calls=[], usage=None)

    failover = FailoverLlmClient([("primary", RecordingLlm())])
    await failover.generate([], session_id="sess-1")
    assert seen["session_id"] == "sess-1"


@pytest.mark.asyncio
async def test_generate_retries_retryable_only(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("sirius.llm.client.asyncio.sleep", no_sleep)
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    fake = FakeOpenAI(
        [FakeApiError("busy", 429)] * 5 + [_response(_message("done"), usage)]
    )
    client = OpenAILlmClient(_provider(), client=fake)
    resp = await client.generate([{"role": "user", "content": "hi"}])
    assert resp.content == "done"
    assert fake.chat.completions.calls == 6

    fake2 = FakeOpenAI([FakeApiError("bad", 400)])
    client2 = OpenAILlmClient(_provider(), client=fake2)
    with pytest.raises(FakeApiError):
        await client2.generate([{"role": "user", "content": "hi"}])
    assert fake2.chat.completions.calls == 1


@pytest.mark.asyncio
async def test_generate_quota_error_fails_without_retry() -> None:
    quota = FakeApiError("Monthly usage limit reached. Resets in 10 days.", 429)
    fake = FakeOpenAI([quota])
    client = OpenAILlmClient(_provider(), client=fake)
    with pytest.raises(FakeApiError):
        await client.generate([{"role": "user", "content": "hi"}])
    assert fake.chat.completions.calls == 1


@pytest.mark.asyncio
async def test_generate_caps_retry_after_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []

    async def record_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("sirius.llm.client.asyncio.sleep", record_sleep)
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    busy = FakeApiError("busy", 429)
    busy.response = SimpleNamespace(headers={"retry-after": "86400"})
    fake = FakeOpenAI([busy, _response(_message("done"), usage)])
    client = OpenAILlmClient(_provider(), client=fake)
    resp = await client.generate([{"role": "user", "content": "hi"}])
    assert resp.content == "done"
    assert fake.chat.completions.calls == 2
    assert slept == [OpenAILlmClient.MAX_RETRY_DELAY_S]


@pytest.mark.asyncio
async def test_generate_rejects_bad_tool_args() -> None:
    bad = {"id": "1", "function": {"name": "x", "arguments": "not-json"}}
    fake = FakeOpenAI([_response(_message(None, [bad]))])
    with pytest.raises(ValueError, match="invalid JSON"):
        await OpenAILlmClient(_provider(), client=fake).generate([])


class FakeLlm:
    def __init__(self, script: list[object]) -> None:
        self._script = list(script)

    async def generate(self, *args: Any, **kwargs: Any) -> Any:
        action = self._script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action


@pytest.mark.asyncio
async def test_failover_switches_and_reports() -> None:
    good = SimpleNamespace(content="ok", tool_calls=[], usage=None)
    failover = FailoverLlmClient(
        [
            ("primary", FakeLlm([FakeApiError("down", 500)])),
            ("backup_1", FakeLlm([good])),
        ]
    )
    resp = await failover.generate([])
    assert resp.content == "ok"
    assert failover.active_provider == "backup_1"


@pytest.mark.asyncio
async def test_failover_all_failed_and_non_retryable() -> None:
    failover = FailoverLlmClient(
        [
            ("primary", FakeLlm([FakeApiError("down", 500)])),
            ("backup_1", FakeLlm([FakeApiError("down", 500)])),
        ],
        cooldown_seconds=60,
        quota_cooldown_seconds=60,
    )
    with pytest.raises(LlmFailoverError, match="All LLM providers failed"):
        await failover.generate([])

    direct = FailoverLlmClient([("primary", FakeLlm([FakeApiError("bad", 400)]))])
    with pytest.raises(FakeApiError):
        await direct.generate([])


@pytest.mark.asyncio
async def test_failover_quota_error_gets_long_cooldown() -> None:
    import time

    quota = FakeApiError("Monthly usage limit reached. Resets in 10 days.", 429)
    failover = FailoverLlmClient(
        [("primary", FakeLlm([quota]))],
        cooldown_seconds=60,
        quota_cooldown_seconds=900,
    )
    with pytest.raises(LlmFailoverError, match="All LLM providers failed"):
        await failover.generate([])
    cooled_until = failover._providers[0].unavailable_until
    assert cooled_until - time.monotonic() > 600


def test_budget_exhaust_rollover_and_estimate() -> None:
    day = date(2026, 9, 7)
    current = [day]
    counter = BudgetCounter(2.0, today=lambda: current[0])
    assert counter.exhausted is False
    counter.add(2.0)
    assert counter.exhausted is True
    current[0] = date(2026, 9, 8)
    assert counter.exhausted is False
    assert counter.spent_usd == 0.0
    with pytest.raises(ValueError):
        counter.add(-1)
    known = estimate_cost_usd("gpt-4o-mini", 1_000_000, 1_000_000)
    assert known == pytest.approx(0.75)
    assert estimate_cost_usd("unknown-model", 0, 0) == 0.0


def _responses_provider() -> LlmProviderConfig:
    return LlmProviderConfig(
        name="primary", model="muse-spark", api_key="sk", protocol="responses"
    )


def _responses_message(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        type="message",
        content=[SimpleNamespace(type="output_text", text=text)],
    )


def _responses_call(call_id: str, name: str, args: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        type="function_call",
        call_id=call_id,
        name=name,
        arguments=json.dumps(args),
    )


def _responses_envelope(
    items: list[SimpleNamespace], usage: SimpleNamespace | None = None
) -> SimpleNamespace:
    return SimpleNamespace(output=items, status="completed", usage=usage)


@pytest.mark.asyncio
async def test_responses_parses_text_and_tool_calls() -> None:
    usage = SimpleNamespace(input_tokens=50, output_tokens=10, total_tokens=60)
    fake = FakeOpenAI([]).with_responses(
        [
            _responses_envelope(
                [
                    _responses_message("hi"),
                    _responses_call("c1", "get_klines", {"a": 1}),
                ],
                usage,
            )
        ]
    )
    client = OpenAILlmClient(_responses_provider(), client=fake)
    resp = await client.generate(
        [{"role": "user", "content": "hi"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "get_klines",
                    "description": "d",
                    "parameters": {"type": "object"},
                },
            }
        ],
        prompt_cache_key="sirius:scan:abc",
    )
    assert resp.content == "hi"
    assert resp.tool_calls[0].id == "c1"
    assert resp.tool_calls[0].name == "get_klines"
    assert resp.usage is not None and resp.usage.prompt_tokens == 50
    sent = fake.responses.last_kwargs
    assert sent["store"] is False
    assert sent["extra_headers"]["x-opencode-session"] == "sirius:scan:abc"
    assert sent["tools"][0]["name"] == "get_klines"


@pytest.mark.asyncio
async def test_responses_replays_history_as_input() -> None:
    fake = FakeOpenAI([]).with_responses(
        [_responses_envelope([_responses_message("done")])]
    )
    client = OpenAILlmClient(_responses_provider(), client=fake)
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "x", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "42"},
    ]
    await client.generate(history)
    sent_input = fake.responses.last_kwargs["input"]
    kinds = [item.get("type", item.get("role")) for item in sent_input]
    assert kinds == ["system", "user", "function_call", "function_call_output"]
    assert sent_input[3] == {
        "type": "function_call_output",
        "call_id": "c1",
        "output": "42",
    }


@pytest.mark.asyncio
async def test_responses_rejects_bad_calls() -> None:
    fake = FakeOpenAI([]).with_responses(
        [
            _responses_envelope(
                [
                    SimpleNamespace(
                        type="function_call", call_id="", name="x", arguments="{}"
                    )
                ]
            )
        ]
    )
    with pytest.raises(ValueError, match="no id"):
        await OpenAILlmClient(_responses_provider(), client=fake).generate([])


@pytest.mark.asyncio
async def test_generate_timeout_raises_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    from openai import APITimeoutError

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("sirius.llm.client.asyncio.sleep", no_sleep)
    import httpx2

    err = APITimeoutError(request=httpx2.Request("POST", "https://x"))
    fake = FakeOpenAI([err])
    client = OpenAILlmClient(_provider(), client=fake)
    with pytest.raises(APITimeoutError):
        await client.generate([{"role": "user", "content": "hi"}])
    assert fake.chat.completions.calls == 1  # no in-provider timeout retries
