from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sirius.core.risk import RiskConfig
from sirius.llm.types import LlmResponse, ToolCall
from sirius.tools import (
    ToolContext,
    ToolResult,
    execute,
    get_spec,
    to_openai_specs,
)

from .prompts import build_prompt_cache_key, build_system_prompt, build_user_prompt

logger = logging.getLogger(__name__)

ToolExecutor = Callable[[str, dict[str, Any], ToolContext], Awaitable[ToolResult]]


@dataclass(frozen=True, slots=True)
class BrainResult:
    content: str | None = None
    steps: int = 0
    reason: str = "completed"
    messages: tuple[dict[str, Any], ...] = ()
    tool_results: tuple[ToolResult, ...] = ()


class BrainLoop:
    """Run the bounded LLM/tool loop used by scanner and order triggers."""

    def __init__(
        self,
        llm: Any,
        *,
        max_steps: int = 64,
        compaction_threshold: float = 0.8,
        max_context_chars: int = 100_000,
        max_parallel_tools: int = 8,
        tool_allow: set[str] | None = None,
        risk: RiskConfig | None = None,
        deps: Any = None,
        executor: ToolExecutor = execute,
    ) -> None:
        if max_steps <= 0:
            raise ValueError("max_steps must be greater than zero")
        if not 0 < compaction_threshold <= 1:
            raise ValueError("compaction_threshold must be between 0 and 1")
        if max_context_chars <= 0:
            raise ValueError("max_context_chars must be greater than zero")
        if max_parallel_tools <= 0:
            raise ValueError("max_parallel_tools must be greater than zero")
        self._llm = llm
        self.max_steps = max_steps
        self.compaction_threshold = compaction_threshold
        self.max_context_chars = max_context_chars
        self.max_parallel_tools = max_parallel_tools
        self.tool_allow = tool_allow
        self._risk = risk if risk is not None else RiskConfig()
        self._deps = deps
        self._executor = executor

    async def run(
        self,
        task: str,
        symbol: str | None = None,
        prompt: str | None = None,
        *,
        trace_id: str | None = None,
        session_id: str | None = None,
    ) -> BrainResult:
        trace_id = trace_id or uuid4().hex
        session_id = session_id or trace_id
        try:
            from sirius.core.logging import trace_id_ctx

            trace_id_ctx.set(trace_id[:8])
        except Exception:
            pass
        logger.info(
            "大脑开始 任务=%s 标的=%s 追踪=%s", task, symbol or "-", trace_id[:8]
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": build_system_prompt(task, self._risk)},
            {"role": "user", "content": build_user_prompt(task, symbol, prompt)},
        ]
        tools = to_openai_specs(self.tool_allow)
        from sirius.tools import tool_fingerprint

        fingerprint = tool_fingerprint(self.tool_allow)
        model_name = getattr(getattr(self._llm, "config", None), "model", None)
        # Failover-style clients expose no .config; the session header must
        # still always be set, so fall back to a stable placeholder.
        system_text = messages[0]["content"]
        cache_key = build_prompt_cache_key(
            task,
            model_name if isinstance(model_name, str) and model_name else "unknown",
            fingerprint,
            system_text if isinstance(system_text, str) else "",
        )
        all_results: list[ToolResult] = []
        last_signature: str | None = None
        repeated = 0

        for step in range(1, self.max_steps + 1):
            self._compact_messages(messages)
            response: LlmResponse
            try:
                response = await self._llm.generate(
                    messages,
                    tools=tools,
                    prompt_cache_key=cache_key,
                    session_id=cache_key,
                )
            except TypeError:
                response = await self._llm.generate(messages, tools=tools)
            if not response.tool_calls:
                messages.append({"role": "assistant", "content": response.content})
                logger.info(
                    "大脑完成 任务=%s 标的=%s 追踪=%s 步数=%s 原因=完成",
                    task,
                    symbol or "-",
                    trace_id[:8],
                    step,
                )
                return BrainResult(
                    content=response.content,
                    steps=step,
                    messages=tuple(messages),
                    tool_results=tuple(all_results),
                )

            logger.info(
                "大脑步骤 步骤=%s 任务=%s 追踪=%s 工具=%s",
                step,
                task,
                trace_id[:8],
                [c.name for c in response.tool_calls],
            )
            messages.append(_assistant_tool_message(response))
            for call in response.tool_calls:
                signature = _tool_signature(call)
                if signature == last_signature:
                    repeated += 1
                else:
                    last_signature = signature
                    repeated = 1
                if repeated >= 3:
                    logger.warning(
                        "大脑重复调用中断 任务=%s 追踪=%s", task, trace_id[:8]
                    )
                    return BrainResult(
                        content="Repeated identical tool call was blocked.",
                        steps=step,
                        reason="repeated_calls",
                        messages=tuple(messages),
                        tool_results=tuple(all_results),
                    )

            results = await self._execute_calls(
                response.tool_calls,
                ToolContext(trace_id=trace_id, session_id=session_id),
            )
            for call, result in zip(response.tool_calls, results, strict=True):
                logger.info(
                    "工具 %s 追踪=%s 成功=%s 输出=%.200s",
                    call.name,
                    trace_id[:8],
                    result.success,
                    result.output.replace("\n", " "),
                )
            all_results.extend(results)
            for call, result in zip(response.tool_calls, results, strict=True):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": result.output,
                    }
                )

        logger.warning(
            "大脑达到最大步数 任务=%s 追踪=%s 步数=%s",
            task,
            trace_id[:8],
            self.max_steps,
        )
        return BrainResult(
            content="Maximum Brain steps reached.",
            steps=self.max_steps,
            reason="max_steps",
            messages=tuple(messages),
            tool_results=tuple(all_results),
        )

    async def _execute_calls(
        self, calls: list[ToolCall], base_context: ToolContext
    ) -> list[ToolResult]:
        results: list[ToolResult | None] = [None] * len(calls)
        safe_indexes: list[int] = []
        unsafe_indexes: list[int] = []
        for index, call in enumerate(calls):
            spec = get_spec(call.name)
            if spec is not None and spec.concurrency_safe:
                safe_indexes.append(index)
            else:
                unsafe_indexes.append(index)

        semaphore = asyncio.Semaphore(self.max_parallel_tools)

        async def run_one(index: int) -> None:
            call = calls[index]
            context = ToolContext(
                trace_id=base_context.trace_id,
                session_id=base_context.session_id,
                tool_call_id=call.id,
                deps=base_context.deps if base_context.deps is not None else self._deps,
            )
            try:
                args = json.loads(call.arguments)
            except (TypeError, json.JSONDecodeError):
                results[index] = ToolResult.fail("Tool arguments are invalid JSON")
                return
            if not isinstance(args, dict):
                results[index] = ToolResult.fail("Tool arguments must be an object")
                return
            async with semaphore:
                try:
                    results[index] = await self._executor(call.name, args, context)
                except Exception as exc:
                    results[index] = ToolResult.fail(str(exc) or exc.__class__.__name__)

        await asyncio.gather(*(run_one(index) for index in safe_indexes))
        for index in unsafe_indexes:
            await run_one(index)
        return [
            result or ToolResult.fail("Tool execution produced no result")
            for result in results
        ]

    def _compact_messages(self, messages: list[dict[str, Any]]) -> None:
        limit = int(self.max_context_chars * self.compaction_threshold)
        if _message_chars(messages) <= limit:
            return
        # Keep the latest model context intact and replace old tool payloads.
        protected = max(2, len(messages) - 6)
        for message in messages[2:protected]:
            if message.get("role") == "tool":
                message["content"] = (
                    "[Earlier tool output compacted; query again if needed.]"
                )
        if _message_chars(messages) > self.max_context_chars:
            for message in messages[2:protected]:
                content = message.get("content")
                if isinstance(content, str) and len(content) > 512:
                    message["content"] = content[:512] + "...[compacted]"


def _assistant_tool_message(response: LlmResponse) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": response.content,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in response.tool_calls
        ],
    }


def _tool_signature(call: ToolCall) -> str:
    try:
        arguments: Any = json.loads(call.arguments)
    except (TypeError, json.JSONDecodeError):
        arguments = call.arguments
    return json.dumps(
        {"name": call.name, "arguments": arguments},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _message_chars(messages: list[dict[str, Any]]) -> int:
    return sum(
        len(json.dumps(message, ensure_ascii=False, default=str))
        for message in messages
    )
