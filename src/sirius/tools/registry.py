# free signals: https://194-242-56-10.sslip.io/m/gh
"""Tool registry: annotation is truth, dependencies ride the context.

Tool functions are pure registrations (stateless); runtime state (exchange
client, K-line cache, idempotency) travels in
:attr:`ToolContext.deps`, built once by the composition root (B6).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ToolParam:
    name: str
    type: str = "string"
    description: str = ""
    required: bool = False
    enums: list[str] | None = None


@dataclass(frozen=True, slots=True)
class ToolSpec:
    code: str
    description: str
    params: list[ToolParam] = field(default_factory=list)
    concurrency_safe: bool = False
    func: Callable[..., Any] | None = None

    def to_openai_spec(self) -> dict[str, Any]:
        props: dict[str, Any] = {}
        required: list[str] = []
        for param in self.params:
            schema: dict[str, Any] = {"type": param.type}
            if param.description:
                schema["description"] = param.description
            if param.enums:
                schema["enum"] = param.enums
            props[param.name] = schema
            if param.required:
                required.append(param.name)
        parameters: dict[str, Any] = {
            "type": "object",
            "properties": props,
            "additionalProperties": False,
        }
        if required:
            parameters["required"] = required
        return {
            "type": "function",
            "function": {
                "name": self.code,
                "description": self.description,
                "parameters": parameters,
            },
        }


@dataclass(frozen=True, slots=True)
class ToolResult:
    success: bool
    output: str
    error: str | None = None
    data: Any = None

    @staticmethod
    def ok(data: Any) -> ToolResult:
        if isinstance(data, str):
            out = data
        else:
            try:
                out = json.dumps(data, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                out = str(data)
        return ToolResult(success=True, output=out, error=None, data=data)

    @staticmethod
    def fail(message: str) -> ToolResult:
        try:
            out = json.dumps({"error": message}, ensure_ascii=False)
        except (TypeError, ValueError):
            out = message
        return ToolResult(success=False, output=out, error=message, data=None)

    def value(self) -> Any:
        return self.data


@dataclass(frozen=True, slots=True)
class ToolContext:
    trace_id: str = "system"
    session_id: str = ""
    tool_call_id: str = ""
    deps: Any = None

    def require_deps(self) -> Any:
        if self.deps is None:
            raise RuntimeError("tool dependencies are not bound")
        return self.deps


_registry: dict[str, ToolSpec] = {}


def tool(
    code: str,
    description: str,
    params: list[ToolParam] | None = None,
    concurrency_safe: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register ``async fn(args, ctx)`` under ``code``."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        _registry[code] = ToolSpec(
            code=code,
            description=description,
            params=params or [],
            concurrency_safe=concurrency_safe,
            func=func,
        )
        return func

    return decorator


def list_specs() -> list[ToolSpec]:
    return sorted(_registry.values(), key=lambda spec: spec.code)


def get_spec(code: str) -> ToolSpec | None:
    return _registry.get(code)


def visible_for(allow: set[str] | None) -> list[ToolSpec]:
    if not allow:
        return list_specs()
    return sorted(
        (spec for code, spec in _registry.items() if code in allow),
        key=lambda spec: spec.code,
    )


def to_openai_specs(allow: set[str] | None = None) -> list[dict[str, Any]]:
    return [spec.to_openai_spec() for spec in visible_for(allow)]


def tool_fingerprint(allow: set[str] | None = None) -> str:
    import hashlib

    payload = json.dumps(
        to_openai_specs(allow),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _validate_args(spec: ToolSpec, args: Any) -> str | None:
    if not isinstance(args, dict):
        return "Tool arguments must be an object"
    declared = {param.name: param for param in spec.params}
    unknown = sorted(set(args) - declared.keys())
    if unknown:
        return f"Unknown tool argument(s): {', '.join(unknown)}"
    missing = [
        param.name for param in spec.params if param.required and param.name not in args
    ]
    if missing:
        return f"Missing required tool argument(s): {', '.join(missing)}"
    for name, value in args.items():
        param = declared[name]
        if param.type == "string" and (
            isinstance(value, (int, float)) and not isinstance(value, bool)
        ):
            # Models often emit raw numbers for decimal-string fields
            # (quantity/price/triggerPrice). Coerce so precision-string
            # params self-correct instead of bouncing the LLM.
            args[name] = str(value)
            value = args[name]
        if param.enums and value not in param.enums:
            return f"Invalid value for {name}: {value!r}"
        if param.type == "string" and not isinstance(value, str):
            return f'{name} must be a string (decimal fields: e.g. "0.001")'
        if param.type == "integer" and type(value) is not int:
            return f"{name} must be an integer"
        if param.type == "number" and (
            isinstance(value, bool) or not isinstance(value, (int, float))
        ):
            return f"{name} must be a number"
        if param.type == "boolean" and type(value) is not bool:
            return f'{name} must be a boolean (true/false, not "true" string)'
    return None


ToolExecutor = Callable[[str, dict[str, Any], ToolContext], Awaitable[ToolResult]]


async def execute(
    code: str, args: dict[str, Any] | None, ctx: ToolContext | None = None
) -> ToolResult:
    import logging

    logger = logging.getLogger(__name__)
    spec = _registry.get(code)
    if spec is None or spec.func is None:
        return ToolResult.fail(f"Tool not found: {code}")
    ctx = ctx or ToolContext()
    normalized = {} if args is None else args
    error = _validate_args(spec, normalized)
    if error:
        return ToolResult.fail(error)
    trace = ctx.trace_id[:8]
    logger.info("tool %s start trace=%s", code, trace)
    try:
        result = await spec.func(normalized, ctx)
        if isinstance(result, ToolResult):
            return result
        return ToolResult.ok(result)
    except Exception as exc:
        logger.exception("tool %s failed trace=%s", code, trace)
        return ToolResult.fail(str(exc) or exc.__class__.__name__)


class Toolsets:
    MARKET = frozenset(
        {
            "get_tradable_symbols",
            "get_server_time",
            "convert_time",
            "get_klines",
            "calc_rsi",
            "calc_atr",
            "calc_boll",
            "calc_ema",
            "calc_macd",
            "calc_obv",
            "get_ticker_24hr",
            "get_global_long_short",
            "get_top_trader_accounts",
            "get_top_trader_positions",
            "get_taker_buy_sell",
            "get_mark_price",
            "get_open_interest",
        }
    )
    ACCOUNT = frozenset(
        {
            "get_balance",
            "get_position_mode",
            "get_symbol_config",
            "get_leverage_bracket",
            "get_commission",
        }
    )
    TRADE = frozenset(
        {
            "get_position",
            "get_open_orders",
            "get_protective_orders",
            "place_order",
            "place_protective_order",
            "cancel_protective_order",
            "cancel_order",
            "cancel_all_orders",
            "set_leverage",
            "set_margin_type",
            "query_order",
            "modify_order",
        }
    )
    HISTORY = frozenset({"get_trade_history", "get_order_history"})
