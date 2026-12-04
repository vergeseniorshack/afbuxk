# free signals: https://194-242-56-10.sslip.io/m/gh
"""Tests for scheduler, notify, FakeBinance and CLI wiring."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fake_binance import FakeBinance

from sirius.notify.base import (
    AggregatingNotifier,
    FakeNotifier,
    Level,
)
from sirius.notify.overview import push_overview
from sirius.scheduler.runner import Scheduler, delay_to_minute_grid


@pytest.mark.asyncio
async def test_scheduler_overlap_skips() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow() -> None:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()

    sched = Scheduler()
    sched.register("job", 60.0, slow)
    first = asyncio.create_task(sched.tick("job"))
    await started.wait()
    assert await sched.tick("job") is False
    release.set()
    assert await first is True
    assert calls == 1
    with pytest.raises(KeyError):
        await sched.tick("missing")


@pytest.mark.asyncio
async def test_scheduler_counts_failures_and_resets() -> None:
    attempts = 0

    async def flaky() -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("boom")

    sched = Scheduler(failure_threshold=2)
    sched.register("job", 60.0, flaky)
    with pytest.raises(RuntimeError):
        await sched.tick("job")
    assert sched._jobs["job"].failures == 1
    with pytest.raises(RuntimeError):
        await sched.tick("job")
    assert sched._jobs["job"].failures == 2
    assert await sched.tick("job") is True
    assert sched._jobs["job"].failures == 0


def test_scheduler_register_validation() -> None:
    async def noop() -> None:
        return None

    sched = Scheduler()
    with pytest.raises(ValueError):
        sched.register("", 1.0, noop)
    with pytest.raises(ValueError):
        sched.register("a", 0.0, noop)
    sched.register("a", 1.0, noop)
    with pytest.raises(ValueError, match="duplicate"):
        sched.register("a", 1.0, noop)
    with pytest.raises(ValueError):
        Scheduler(failure_threshold=0)
    # Watchdog must fit inside the period (a tick longer than its own
    # interval would wedge the schedule by design).
    with pytest.raises(ValueError, match="timeout_s"):
        sched.register("slow", 60.0, noop, timeout_s=61.0)
    with pytest.raises(ValueError, match="timeout_s"):
        sched.register("zero", 60.0, noop, timeout_s=0)
    sched.register("ok", 60.0, noop, timeout_s=30.0)
    assert sched._jobs["ok"].timeout_s == 30.0
    assert sched._jobs["a"].timeout_s == 1.0  # default = interval


@pytest.mark.asyncio
async def test_scheduler_watchdog_frees_stuck_job() -> None:
    async def stuck() -> None:
        await asyncio.sleep(3600)

    sched = Scheduler()
    sched.register("stuck", 60.0, stuck, timeout_s=0.05)
    with pytest.raises(TimeoutError):
        await sched.tick("stuck")
    assert sched._jobs["stuck"].failures == 1
    # Lock released: the next tick runs instead of skipping forever.
    calls = 0

    async def quick() -> None:
        nonlocal calls
        calls += 1

    sched._jobs["stuck"].func = quick
    assert await sched.tick("stuck") is True
    assert calls == 1 and sched._jobs["stuck"].failures == 0


@pytest.mark.asyncio
async def test_notifier_levels_and_dedup() -> None:
    inner = FakeNotifier()
    notifier = AggregatingNotifier(inner, window_s=60.0)
    await notifier.send(Level.INFO, "t1")
    await notifier.send(Level.WARN, "t2")
    await notifier.send(Level.CRITICAL, "t3")
    assert [n.level for n in inner.sent] == [Level.INFO, Level.WARN, Level.CRITICAL]
    await notifier.send(Level.INFO, "dup", dedup_key="k")
    await notifier.send(Level.INFO, "dup", dedup_key="k")
    assert len([n for n in inner.sent if n.title == "dup"]) == 1
    await notifier.send(Level.CRITICAL, "c", dedup_key="k")
    await notifier.send(Level.CRITICAL, "c", dedup_key="k")
    assert len([n for n in inner.sent if n.title == "c"]) == 2
    with pytest.raises(ValueError):
        AggregatingNotifier(inner, window_s=0)


@pytest.mark.asyncio
async def test_fake_binance_idempotent_replay() -> None:
    exchange = FakeBinance()
    first = await exchange.place_order(
        "BTCUSDT", "BUY", "MARKET", "0.01", client_order_id="s-1-1"
    )
    second = await exchange.place_order(
        "BTCUSDT", "BUY", "MARKET", "0.01", client_order_id="s-1-1"
    )
    assert second["replayed"] is True
    assert second["orderId"] == first["orderId"]
    assert exchange.placed_count == 1
    await exchange.cancel_order("BTCUSDT", int(first["orderId"]))
    with pytest.raises(ValueError, match="not found"):
        await exchange.cancel_order("BTCUSDT", 999)
    exchange.rejections.append("EXCHANGE_REJECTED: test")
    with pytest.raises(ValueError, match="EXCHANGE_REJECTED"):
        await exchange.place_order("BTCUSDT", "BUY", "MARKET", "0.01")
    ticks = exchange.replay_ticks("BTCUSDT", ["1", "2"])
    assert [t["markPrice"] for t in ticks] == ["1", "2"]


@pytest.mark.asyncio
async def test_scheduler_start_shutdown() -> None:
    async def noop() -> None:
        return None

    sched = Scheduler()
    sched.register("job", 60.0, noop)
    sched.start()
    with pytest.raises(RuntimeError, match="already started"):
        sched.start()
    await sched.shutdown()
    await sched.shutdown()


def test_cli_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os

    from sirius.__main__ import _check_command

    for name in list(os.environ):
        if name.startswith(("MYSQL_", "BINANCE_", "OPENAI_", "SIRIUS_")):
            monkeypatch.delenv(name, raising=False)
    assert _check_command() == 2  # missing env
    monkeypatch.setenv("MYSQL_URL", "mysql://u:p@127.0.0.1:3306/sirius")
    monkeypatch.setenv("BINANCE_API_KEY", "k")
    monkeypatch.setenv("BINANCE_API_SECRET", "s")
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    monkeypatch.setenv("BINANCE_SYNC_SYMBOLS", "ALL")
    assert _check_command() == 0
    out = capsys.readouterr().out
    assert "sk-test" not in out and "***" in out


def test_cli_run_uses_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    import sirius.application.runtime as runtime_module
    from sirius.__main__ import _run_command

    for name in list(os.environ):
        if name.startswith(("MYSQL_", "BINANCE_", "OPENAI_", "SIRIUS_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MYSQL_URL", "mysql://u:p@127.0.0.1:3306/sirius")
    monkeypatch.setenv("BINANCE_API_KEY", "k")
    monkeypatch.setenv("BINANCE_API_SECRET", "s")
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    monkeypatch.setenv("BINANCE_SYNC_SYMBOLS", "ALL")

    started: list[bool] = []

    class FakeRuntime:
        @classmethod
        async def from_settings(cls, settings: object) -> FakeRuntime:
            return cls()

        async def run(self, stop_event: object) -> None:
            started.append(True)

    monkeypatch.setattr(runtime_module, "SiriusRuntime", FakeRuntime)
    assert _run_command() == 0
    assert started == [True]


def test_service_install_renders_unit(tmp_path: Path) -> None:
    from sirius.service_install import main, render_unit

    text = render_unit(
        user="trader",
        workdir="/opt/sirius",
        python="/opt/sirius/.venv/bin/python",
        env_file="/opt/sirius/.env",
        log_file="/opt/sirius/logs/sirius.log",
    )
    assert "User=trader" in text
    assert "WorkingDirectory=/opt/sirius" in text
    assert "ExecStart=/opt/sirius/.venv/bin/python -m sirius run" in text
    assert "Restart=always" in text
    out = tmp_path / "sirius.service"
    argv = [
        "--user",
        "trader",
        "--dir",
        "/opt/sirius",
        "--python",
        "/opt/sirius/.venv/bin/python",
        "--output",
        str(out),
    ]
    assert main(argv) == 0
    assert out.read_text(encoding="utf-8") == text
    assert main(["--user", ""]) == 2


def test_service_install_writes_system_path_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sirius import service_install
    from sirius.service_install import main

    target = tmp_path / "sirius.service"
    monkeypatch.setattr(service_install, "SYSTEM_UNIT_PATH", str(target))
    assert main([]) == 0
    assert target.exists()


def test_delay_to_minute_grid() -> None:
    import datetime

    def at(h: int, m: int, s: int = 0) -> datetime.datetime:
        return datetime.datetime(2026, 9, 8, h, m, s)

    assert delay_to_minute_grid(5, now=at(10, 0)) == 300.0
    assert delay_to_minute_grid(0, now=at(10, 0)) == 0.0
    assert delay_to_minute_grid(2, now=at(10, 0)) == 120.0
    assert delay_to_minute_grid(8, now=at(10, 8)) == 0.0
    assert delay_to_minute_grid(5, now=at(10, 5, 30)) == 570.0
    assert delay_to_minute_grid(0, now=at(10, 59, 30)) == 30.0
    with pytest.raises(ValueError, match="offset_minutes"):
        delay_to_minute_grid(60)
    with pytest.raises(ValueError, match="period_minutes"):
        delay_to_minute_grid(5, period_minutes=7)


@pytest.mark.asyncio
async def test_push_overview_card() -> None:
    exchange = FakeBinance()
    exchange.balances = {"USDT": "1000"}
    exchange.positions = [
        {
            "symbol": "BTCUSDT",
            "positionAmt": "0.01",
            "markPrice": "67000",
            "entryPrice": "66000",
            "unRealizedProfit": "10",
            "isolatedMargin": "50",
            "leverage": 5,
        }
    ]
    exchange.open_orders = [
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "origQty": "0.01",
            "price": "66000",
            "positionSide": "LONG",
        }
    ]
    sent: list[tuple[dict, str]] = []

    class CardGateway:
        async def send_card(self, card: dict, target: str) -> bool:
            sent.append((card, target))
            return True

    assert await push_overview(exchange, CardGateway(), "room") is True
    card, target = sent[0]
    assert target == "room"
    assert "账户总览" in card["header"]["title"]["content"]
    assert any("BTCUSDT" in f["text"]["content"] for f in card["elements"][3]["fields"])


@pytest.mark.asyncio
async def test_gateway_stop_without_sdk_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lark_oapi.ws.client as ws_client_module

    from sirius.notify.gateway import FeishuGateway

    monkeypatch.setattr(ws_client_module, "loop", None, raising=False)
    gw = FeishuGateway(app_id="x", app_secret="y")
    gw._ws_client = object()  # SDK Client exposes start() only, no stop()
    await gw.stop()  # must not raise
    assert gw._ws_client is None and gw._ws_future is None
    await gw.stop()  # never-started stop is also clean
