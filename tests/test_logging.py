# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for core.logging (trace propagation, audit schema)."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from sirius.core.logging import audit_event, trace_id_ctx


def _audit_payload(caplog: pytest.LogCaptureFixture) -> dict[str, object]:
    assert len(caplog.records) == 1
    text = caplog.records[0].getMessage()
    assert text.startswith("audit ")
    return json.loads(text[len("audit ") :])


def test_trace_propagates_across_concurrent_tasks() -> None:
    seen: dict[str, str] = {}

    async def worker(name: str, trace: str) -> None:
        trace_id_ctx.set(trace)
        await asyncio.sleep(0)
        seen[name] = trace_id_ctx.get()

    async def main() -> None:
        await asyncio.gather(worker("a", "trace-a"), worker("b", "trace-b"))

    asyncio.run(main())
    assert seen == {"a": "trace-a", "b": "trace-b"}


def test_audit_event_schema_and_trace(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("sirius.test.audit")
    trace_id_ctx.set("abc123")
    with caplog.at_level(logging.INFO, logger="sirius.test.audit"):
        audit_event(
            logger,
            "tool_call",
            symbol="BTCUSDT",
            tool="get_klines",
            success=True,
            latency_ms=12,
            invented_field="dropped",
        )
    payload = _audit_payload(caplog)
    assert payload["event"] == "tool_call"
    assert payload["trace_id"] == "abc123"
    assert payload["symbol"] == "BTCUSDT"
    assert "invented_field" not in payload


def test_audit_event_rejects_unknown_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("sirius.test.audit")
    with pytest.raises(ValueError, match="unknown audit event"):
        audit_event(logger, "hacked")
    assert caplog.records == []
