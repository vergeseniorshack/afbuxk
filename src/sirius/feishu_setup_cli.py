"""Bind a Feishu/Lark app by QR code and store credentials in MySQL."""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Sequence

from sirius.infra.mysql.pool import MySQLPool
from sirius.notify.config import FeishuConfigStore
from sirius.notify.setup import run_feishu_setup

from .db.settings_store import SettingsStore


async def _run(domain: str) -> bool:
    try:
        from dotenv import load_dotenv

        load_dotenv(override=False)
    except ImportError:
        pass
    mysql_url = os.getenv("MYSQL_URL")
    if not mysql_url:
        raise ValueError("MYSQL_URL is required")
    pool = await MySQLPool.from_url(mysql_url)
    try:
        result = await asyncio.to_thread(run_feishu_setup, domain=domain)
        if result is None:
            return False
        config_store = FeishuConfigStore(SettingsStore(pool))
        await config_store.save_credentials(
            result["app_id"], result["app_secret"], result["domain"]
        )
        if result.get("open_id"):
            await config_store.set_push_target(result["open_id"])
            await config_store.add_allowed_user(result["open_id"])
        return True
    finally:
        await pool.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bind a Feishu/Lark app by QR code")
    parser.add_argument("--domain", choices=("feishu", "lark"), default="feishu")
    args = parser.parse_args(argv)
    try:
        completed = asyncio.run(_run(args.domain))
    except (KeyboardInterrupt, ValueError) as exc:
        if isinstance(exc, ValueError):
            print(str(exc))
        return 1
    if completed:
        print("Feishu binding completed. Restart Sirius to connect the bot.")
        return 0
    print("Feishu binding was cancelled or timed out.")
    return 1
