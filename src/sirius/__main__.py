# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""CLI entry point: ``sirius check|doctor|run``."""

from __future__ import annotations

import argparse
import asyncio
import sys

from sirius.core.config import Settings
from sirius.core.logging import setup_logging


def _check_command() -> int:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"config invalid: {exc}", file=sys.stderr)
        return 2
    print(settings.describe())
    return 0


def _doctor_command() -> int:
    from sirius.doctor import doctor

    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"config invalid: {exc}", file=sys.stderr)
        return 2
    results = asyncio.run(doctor(settings))
    code = 0
    for result in results:
        status = "OK" if result.ok else "FAIL"
        print(f"{status} {result.name}: {result.detail}")
        if not result.ok:
            code = 1
    return code


def _run_command() -> int:
    from sirius.application.runtime import SiriusRuntime
    from sirius.core.config import Settings

    try:
        from dotenv import load_dotenv

        load_dotenv(override=False)
    except ImportError:
        pass
    import asyncio
    import logging
    import signal

    logger = logging.getLogger(__name__)

    async def _amain() -> None:
        settings = Settings.from_env()
        runtime = await SiriusRuntime.from_settings(settings)
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop_event.set)
            except NotImplementedError:
                pass
        logger.info(
            "Sirius running (scan=%ss manage=%ss sync=%ss)",
            settings.schedule.scan_interval_s,
            settings.schedule.manage_interval_s,
            settings.schedule.sync_interval_s,
        )
        await runtime.run(stop_event)

    try:
        asyncio.run(_amain())
    except ValueError as exc:
        print(f"startup failed: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"startup failed: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> None:
    """Dispatch ``check`` (default), ``doctor`` and ``run``."""
    setup_logging()
    try:
        from dotenv import load_dotenv

        load_dotenv(override=False)
    except ImportError:
        pass
    from sirius.core.netenv import sanitize_proxy_env

    sanitize_proxy_env()
    parser = argparse.ArgumentParser(prog="sirius")
    parser.add_argument(
        "command", nargs="?", default="check", choices=("check", "doctor", "run")
    )
    args = parser.parse_args(argv)
    if args.command == "doctor":
        raise SystemExit(_doctor_command())
    if args.command == "run":
        raise SystemExit(_run_command())
    raise SystemExit(_check_command())


if __name__ == "__main__":
    main()
