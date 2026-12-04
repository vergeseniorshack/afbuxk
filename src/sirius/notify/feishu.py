# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Feishu Notifier: gateway sender behind the Notifier ABC."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from .base import Level, Notifier

logger = logging.getLogger(__name__)

_PREFIX = {Level.INFO: "", Level.WARN: "⚠️ ", Level.CRITICAL: "🚨 "}
MAX_TEXT = 8000


class FeishuNotifier(Notifier):
    """Send levelled messages to the bound push target (never raises)."""

    def __init__(
        self,
        gateway: Any,
        target: Callable[[], Awaitable[str]],
    ) -> None:
        self._gateway = gateway
        self._target = target

    async def send(
        self,
        level: Level,
        title: str,
        body: str = "",
        *,
        dedup_key: str | None = None,
    ) -> None:
        _ = dedup_key
        try:
            target = await self._target()
            if not target:
                logger.warning("feishu notify dropped (no push target): %s", title)
                return
            text = f"{_PREFIX[level]}{title}"
            if body:
                text += f"\n{body}"
            await self._gateway.send_text(text[:MAX_TEXT], target)
        except Exception:
            logger.exception("feishu notify failed: %s", title)
