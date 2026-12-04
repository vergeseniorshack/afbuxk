# free signals: https://194-242-56-10.sslip.io/m/gh
"""Notification abstraction (levels, dedup, fake sink for tests).

The real Feishu sender lands in B6; business code only depends on
:class:`Notifier`.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum


class Level(str, Enum):
    INFO = "INFO"
    WARN = "WARN"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class Notification:
    level: Level
    title: str
    body: str = ""


class Notifier(ABC):
    """Levelled notification sink."""

    @abstractmethod
    async def send(
        self,
        level: Level,
        title: str,
        body: str = "",
        *,
        dedup_key: str | None = None,
    ) -> None:
        """Send one notification (implementations must not raise on INFO)."""


class AggregatingNotifier(Notifier):
    """Merge repeated non-critical notifications inside a time window."""

    def __init__(
        self,
        inner: Notifier,
        *,
        window_s: float = 60.0,
    ) -> None:
        if window_s <= 0:
            raise ValueError("window_s must be greater than zero")
        self._inner = inner
        self._window_s = window_s
        self._last_sent: dict[str, float] = {}

    async def send(
        self,
        level: Level,
        title: str,
        body: str = "",
        *,
        dedup_key: str | None = None,
    ) -> None:
        if level is Level.CRITICAL or not dedup_key:
            await self._inner.send(level, title, body, dedup_key=dedup_key)
            return
        now = time.monotonic()
        last = self._last_sent.get(dedup_key, 0.0)
        if now - last < self._window_s:
            return
        self._last_sent[dedup_key] = now
        await self._inner.send(level, title, body, dedup_key=dedup_key)


class FakeNotifier(Notifier):
    """In-memory sink for tests."""

    def __init__(self) -> None:
        self.sent: list[Notification] = []

    async def send(
        self,
        level: Level,
        title: str,
        body: str = "",
        *,
        dedup_key: str | None = None,
    ) -> None:
        _ = dedup_key
        self.sent.append(Notification(level, title, body))
