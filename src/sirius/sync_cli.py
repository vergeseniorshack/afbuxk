# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""One-shot command for synchronizing Binance history into MySQL."""

from __future__ import annotations

import asyncio
import json

from sirius.core.config import Settings
from sirius.core.logging import setup_logging
from sirius.infra.binance.rest import BinanceFuturesRestClient
from sirius.infra.mysql.pool import MySQLPool
from sirius.sync.service import BinanceSyncService
from sirius.sync.store import MySQLSyncStore


async def _sync_once() -> None:
    setup_logging()
    try:
        from dotenv import load_dotenv

        load_dotenv(override=False)
    except ImportError:
        pass
    from sirius.core.netenv import sanitize_proxy_env

    sanitize_proxy_env()
    settings = Settings.from_env()
    pool = await MySQLPool.from_url(settings.mysql_url)
    client = BinanceFuturesRestClient(settings.binance)
    try:
        service = BinanceSyncService(client, MySQLSyncStore(pool), settings.sync)
        summary = await service.sync_once()
    finally:
        await client.close()
        await pool.close()
    print(
        json.dumps(
            {
                "window_start_ms": summary.window_start_ms,
                "window_end_ms": summary.window_end_ms,
                "counts": summary.counts,
            },
            sort_keys=True,
        )
    )


def main() -> None:
    """Run one synchronization cycle."""

    try:
        asyncio.run(_sync_once())
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
