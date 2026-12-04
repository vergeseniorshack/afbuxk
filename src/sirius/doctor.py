"""Connectivity self-check: DB / Binance / LLM / Feishu.

Exit code 0 only when every check is OK (Feishu reports SKIP until B6
binds credentials; SKIP counts as failure for the exit code).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sirius.core.config import Settings


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


async def _check_db(settings: Settings) -> CheckResult:
    from sirius.infra.mysql.pool import MySQLPool

    try:
        pool = await MySQLPool.from_url(settings.mysql_url)
    except Exception as exc:
        return CheckResult("db", False, str(exc) or exc.__class__.__name__)
    try:
        ok = await pool.ping()
        return CheckResult("db", ok, "ping ok" if ok else "ping mismatch")
    except Exception as exc:
        return CheckResult("db", False, str(exc) or exc.__class__.__name__)
    finally:
        await pool.close()


async def _check_binance(settings: Settings) -> CheckResult:
    from sirius.infra.binance.rest import BinanceFuturesRestClient

    try:
        client = BinanceFuturesRestClient(settings.binance)
        await client.test_connectivity()
        await client.exchange_info()
        await client.close()
        return CheckResult("binance", True, "connectivity + exchange_info ok")
    except Exception as exc:
        return CheckResult("binance", False, str(exc) or exc.__class__.__name__)


async def _check_llm(settings: Settings) -> CheckResult:
    try:
        from openai import AsyncOpenAI

        provider = settings.llm_providers[0]
        client = AsyncOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url,
            timeout=provider.timeout_s,
            max_retries=0,
        )
        try:
            await client.models.list()
            return CheckResult("llm", True, f"{provider.model} reachable")
        finally:
            await client.close()
    except Exception as exc:
        return CheckResult("llm", False, str(exc) or exc.__class__.__name__)


async def _check_feishu(settings: Settings) -> CheckResult:
    _ = settings
    # B6 wires the real binding check (DB settings + gateway handshake).
    return CheckResult("feishu", False, "SKIP: not bound yet (B6)")


async def doctor(settings: Settings) -> list[CheckResult]:
    """Run all four connectivity checks concurrently."""
    results = await asyncio.gather(
        _check_db(settings),
        _check_binance(settings),
        _check_llm(settings),
        _check_feishu(settings),
    )
    return list(results)
