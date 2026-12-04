from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from typing import Any

from sirius.core.config import LlmProviderConfig, Settings

from .client import OpenAILlmClient, is_quota_error
from .types import LlmResponse, Usage


class LlmFailoverError(RuntimeError):
    """Raised when no configured LLM provider can serve a request."""


@dataclass(slots=True)
class _ProviderState:
    name: str
    client: Any
    unavailable_until: float = 0.0


class FailoverLlmClient:
    """Try configured OpenAI-compatible providers in priority order."""

    def __init__(
        self,
        providers: list[tuple[str, Any]],
        *,
        cooldown_seconds: float = 120.0,
        quota_cooldown_seconds: float = 900.0,
    ) -> None:
        if not providers:
            raise ValueError("At least one LLM provider is required")
        if cooldown_seconds <= 0 or quota_cooldown_seconds <= 0:
            raise ValueError("LLM cooldowns must be greater than zero")
        self._providers = [_ProviderState(name, client) for name, client in providers]
        self._cooldown_seconds = cooldown_seconds
        self._quota_cooldown_seconds = quota_cooldown_seconds
        self.active_provider: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> FailoverLlmClient:
        providers = [
            (provider.name, OpenAILlmClient(provider))
            for provider in settings.llm_providers
        ]
        return cls(providers)

    @property
    def last_usage(self) -> Usage | None:
        provider = next(
            (p for p in self._providers if p.name == self.active_provider), None
        )
        if provider is None:
            return None
        usage = getattr(provider.client, "last_usage", None)
        return usage if isinstance(usage, Usage) else None

    @classmethod
    def from_provider_configs(
        cls, providers: list[LlmProviderConfig]
    ) -> FailoverLlmClient:
        return cls(
            [(provider.name, OpenAILlmClient(provider)) for provider in providers]
        )

    async def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] = "auto",
        prompt_cache_key: str | None = None,
        session_id: str | None = None,
    ) -> LlmResponse:
        errors: list[str] = []
        now = time.monotonic()
        attempted = False
        for provider in self._providers:
            if provider.unavailable_until > now:
                continue
            attempted = True
            try:
                try:
                    response = await provider.client.generate(
                        messages,
                        tools=tools,
                        tool_choice=tool_choice,
                        prompt_cache_key=prompt_cache_key,
                        session_id=session_id,
                    )
                except TypeError:
                    response = await provider.client.generate(
                        messages, tools=tools, tool_choice=tool_choice
                    )
            except Exception as exc:
                if not _should_failover(exc):
                    raise
                cooldown = (
                    self._quota_cooldown_seconds
                    if _is_quota_error(exc)
                    else self._cooldown_seconds
                )
                provider.unavailable_until = time.monotonic() + cooldown
                errors.append(f"{provider.name}: {exc}")
                continue
            self.active_provider = provider.name
            final: LlmResponse = response
            return final

        if not attempted:
            raise LlmFailoverError("All LLM providers are in cooldown")
        raise LlmFailoverError("All LLM providers failed: " + "; ".join(errors))

    async def close(self) -> None:
        for provider in self._providers:
            close = getattr(provider.client, "close", None)
            if not callable(close):
                close = getattr(provider.client, "aclose", None)
            if callable(close):
                result = close()
                if inspect.isawaitable(result):
                    await result


def _status_code(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _is_quota_error(exc: Exception) -> bool:
    return is_quota_error(exc)


def _should_failover(exc: Exception) -> bool:
    status = _status_code(exc)
    if status in {408, 409, 429} or status is not None and 500 <= status < 600:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError, asyncio.TimeoutError)):
        return True
    return _is_quota_error(exc)
