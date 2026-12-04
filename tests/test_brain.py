# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for BrainLoop (Fake LLM + Fake tools, no network)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from sirius.brain import BrainLoop, build_user_prompt
from sirius.llm.types import LlmResponse, ToolCall
from sirius.tools import ToolContext, ToolResult


def _call(call_id: str, name: str, args: dict[str, Any]) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(args))


def _resp(content: str | None, calls: list[ToolCall] | None = None) -> LlmResponse:
    return LlmResponse(content=content, tool_calls=calls or [])


class FakeLlm:
    def __init__(self, script: list[LlmResponse]) -> None:
        self._script = list(script)
        self.requests: list[dict[str, Any]] = []

    async def generate(self, messages: Any, **kwargs: Any) -> LlmResponse:
        self.requests.append({"messages": messages, **kwargs})
        return self._script.pop(0)


async def _ok_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    return ToolResult.ok({"tool": name, "args": args})


def test_brain_tool_flow_returns_summary() -> None:
    llm = FakeLlm(
        [
            _resp(
                None,
                [
                    _call("1", "get_balance", {}),
                    _call("2", "get_ticker_24hr", {"symbol": "BTCUSDT"}),
                ],
            ),
            _resp("No setup, skipped."),
        ]
    )
    brain = BrainLoop(llm, max_steps=64, executor=_ok_tool)
    import asyncio

    result = asyncio.run(brain.run("scan"))
    assert result.content == "No setup, skipped."
    assert result.steps == 2
    assert len(result.tool_results) == 2
    assert result.reason == "completed"


def test_brain_repeated_calls_and_completion() -> None:
    same = [_resp(None, [_call("1", "get_balance", {})])] * 3
    brain = BrainLoop(FakeLlm(same), max_steps=64, executor=_ok_tool)
    import asyncio

    stopped = asyncio.run(brain.run("scan"))
    assert stopped.reason == "repeated_calls"

    for content in ["done", None, "thinking..."]:
        brain2 = BrainLoop(FakeLlm([_resp(content)]), executor=_ok_tool)
        finished = asyncio.run(brain2.run("scan"))
        assert finished.content == content
        assert finished.reason == "completed"


def test_brain_max_steps_and_bad_args() -> None:
    async def boom(name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raise RuntimeError("tool down")

    script = [_resp(None, [_call(str(i), "x", {"n": i})]) for i in range(70)]
    brain = BrainLoop(FakeLlm(script), max_steps=5, executor=boom)
    import asyncio

    capped = asyncio.run(brain.run("scan"))
    assert (capped.reason, capped.steps) == ("max_steps", 5)

    async def echo(name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult.ok("ok")

    # invalid JSON arguments are produced by crafting the call directly
    bad_call = ToolCall(id="bad-json", name="x", arguments="{oops")
    brain2_llm = FakeLlm([_resp(None, [bad_call]), _resp("done")])
    brain3 = BrainLoop(brain2_llm, executor=echo)
    done = asyncio.run(brain3.run("scan"))
    assert done.content == "done" and len(done.tool_results) == 1
    assert done.tool_results[0].success is False


def test_brain_constructor_validation_and_prompts() -> None:
    llm = FakeLlm([_resp("done")])
    with pytest.raises(ValueError):
        BrainLoop(llm, max_steps=0)
    with pytest.raises(ValueError):
        BrainLoop(llm, compaction_threshold=0)
    with pytest.raises(ValueError):
        BrainLoop(llm, max_context_chars=0)
    with pytest.raises(ValueError):
        BrainLoop(llm, max_parallel_tools=0)
    user = build_user_prompt("scan", symbol="btcusdt", prompt="extra")
    assert "Task: scan" in user and "BTCUSDT" in user and "extra" in user


def test_system_carries_risk_and_tasks_are_explicit() -> None:
    from sirius.brain import build_system_prompt
    from sirius.brain.prompts import TASK_PROMPTS
    from sirius.core.risk import RiskConfig

    system = build_system_prompt(risk=RiskConfig(max_leverage=5))
    assert "1-5x" in system and "ISOLATED" in system
    assert "clear setup" in system and "one-line summary" in system
    assert "Money doctrine" in system and "R:R>=3" in system
    assert "STOP in the same run" in system
    # Tasks now carry approved checklists (no longer neutral by design).
    assert "get_tradable_symbols" in TASK_PROMPTS["scan"]
    assert "at most 3 symbols" in TASK_PROMPTS["scan"]
    assert "get_protective_orders" in TASK_PROMPTS["manage_position"]
    assert "leave it alone" in TASK_PROMPTS["manage_position"]
    assert "get_open_orders" in TASK_PROMPTS["manage_order"]
    assert set(TASK_PROMPTS) == {
        "scan",
        "manage_position",
        "manage_order",
    }


def test_brain_loop_uses_custom_risk() -> None:
    import asyncio

    from sirius.core.risk import RiskConfig

    llm = FakeLlm([_resp("done")])
    brain = BrainLoop(llm, risk=RiskConfig(max_leverage=3))
    asyncio.run(brain.run("scan"))
    system = llm.requests[0]["messages"][0]["content"]
    assert "1-3x" in system


@pytest.mark.asyncio
async def test_brain_binds_deps_to_real_tools() -> None:
    """Regression: default executor must receive runtime deps (prod bug)."""
    from fake_binance import FakeBinance

    from sirius.tools import IdGenerator, ToolDeps
    from sirius.tools.kline_cache import KlineCache

    exchange = FakeBinance()

    async def fetch(symbol: str, interval: str, limit: int) -> object:
        return await exchange.klines(symbol, interval, limit)

    deps = ToolDeps(
        client=exchange,
        cache=KlineCache(fetch),
        ids=IdGenerator(),
    )
    llm = FakeLlm([_resp(None, [_call("1", "get_balance", {})]), _resp("done")])
    brain = BrainLoop(llm, deps=deps)  # default registry executor
    result = await brain.run("scan")
    assert result.content == "done"
    assert len(result.tool_results) == 1
    assert result.tool_results[0].success is True

    nodeps = BrainLoop(
        FakeLlm([_resp(None, [_call("1", "get_balance", {})]), _resp("done")])
    )
    failed = await nodeps.run("scan")
    assert failed.tool_results[0].success is False


def test_brain_always_sets_session_without_llm_config() -> None:
    """Regression: config-less clients (failover) must still send session."""

    import asyncio

    seen: dict[str, object] = {}

    class ConfiglessLlm:
        config = None  # FailoverLlmClient exposes no .config

        async def generate(self, messages: object, **kwargs: object) -> object:
            seen.update(kwargs)
            return _resp("done")

    asyncio.run(BrainLoop(ConfiglessLlm()).run("scan"))  # type: ignore[arg-type]
    assert isinstance(seen.get("prompt_cache_key"), str)
    assert seen["session_id"] == seen["prompt_cache_key"]
    assert seen["prompt_cache_key"].startswith("sirius:scan:")


def test_cache_key_covers_system_text() -> None:
    from sirius.brain.prompts import build_prompt_cache_key

    base = build_prompt_cache_key("scan", "m", "fp", "system v1")
    assert base.startswith("sirius:scan:")
    assert build_prompt_cache_key("scan", "m", "fp", "system v1") == base
    assert build_prompt_cache_key("scan", "m", "fp", "system v2") != base
