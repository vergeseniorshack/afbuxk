# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for B6: jobs, reconcile, feishu, runtime."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fake_binance import FakeBinance

from sirius.application.jobs import BusinessTaskRunner
from sirius.application.reconcile import reconcile
from sirius.brain import BrainResult
from sirius.core.config import (
    BinanceConfig,
    LlmProviderConfig,
    MarketConfig,
    RiskConfig,
    ScheduleConfig,
    Settings,
    SyncConfig,
)
from sirius.db.settings_store import SettingsStore
from sirius.notify.base import FakeNotifier, Level
from sirius.notify.config import FeishuConfig, FeishuConfigStore
from sirius.notify.feishu import FeishuNotifier
from sirius.notify.runner import FeishuRunner
from sirius.tools import IdGenerator, ToolDeps
from sirius.tools.kline_cache import KlineCache


class FakeBrain:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.prompts: list[str] = []

    async def run(
        self, task: str, symbol: str | None = None, prompt: str | None = None
    ) -> BrainResult:
        self.calls.append((task, symbol))
        self.prompts.append(prompt or "")
        return BrainResult(content="done", steps=1)


def _deps(exchange: FakeBinance) -> ToolDeps:
    async def fetch(symbol: str, interval: str, limit: int) -> Any:
        return await exchange.klines(symbol, interval, limit)

    return ToolDeps(
        client=exchange,
        cache=KlineCache(fetch),
        ids=IdGenerator(),
    )


@pytest.mark.asyncio
async def test_jobs_scan_and_manage_fanout() -> None:
    exchange = FakeBinance()
    exchange.positions = [{"symbol": "BTCUSDT", "positionAmt": "1"}]
    brain = FakeBrain()
    runner = BusinessTaskRunner(brain, _deps(exchange))  # type: ignore[arg-type]
    scan = await runner.run("scan")
    assert isinstance(scan, BrainResult) and scan.content == "done"
    managed = await runner.run("manage_position")
    assert managed.symbols == ("BTCUSDT",)
    assert ("manage_position", "BTCUSDT") in brain.calls
    with pytest.raises(ValueError, match="unsupported"):
        await runner.run("nope")


@pytest.mark.asyncio
async def test_jobs_brain_error_collected() -> None:
    class Boom(FakeBrain):
        async def run(
            self, task: str, symbol: str | None = None, prompt: str | None = None
        ) -> BrainResult:
            raise RuntimeError("llm down")

    exchange = FakeBinance()
    exchange.positions = [{"symbol": "BTCUSDT", "positionAmt": "1"}]
    runner = BusinessTaskRunner(Boom(), _deps(exchange))  # type: ignore[arg-type]
    result = await runner.run("manage_position")
    assert result.results == () and len(result.errors) == 1


class FakePoolConn:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self.committed = False

    async def __aenter__(self) -> FakePoolConn:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def cursor(self, *args: Any) -> FakePoolConn:
        return self

    async def execute(self, sql: str, params: Any = None) -> None:
        return None

    async def fetchall(self) -> list[Any]:
        return list(self._rows)

    async def fetchone(self) -> Any:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        return None


class FakePool:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def conn(self) -> FakePoolConn:
        return FakePoolConn(self._rows)

    async def close(self) -> None:
        return None


class LockCursor(FakePoolConn):
    def __init__(self) -> None:
        super().__init__([])
        self.holder = ""

    async def execute(self, sql: str, params: Any = None) -> None:
        if sql.strip().upper().startswith("INSERT") and params:
            self.holder = str(params[1])

    async def fetchone(self) -> Any:
        return {"value": self.holder}


class LockPool(FakePool):
    def __init__(self) -> None:
        super().__init__([])
        self.cursor_obj = LockCursor()

    def conn(self) -> LockCursor:
        return self.cursor_obj


@pytest.mark.asyncio
async def test_reconcile_warns_on_mismatch() -> None:
    exchange = FakeBinance()
    exchange.positions = [{"symbol": "BTCUSDT", "positionAmt": "1"}]
    report = await reconcile(exchange, FakePool([{"symbol": "ETHUSDT"}]))
    assert report.position_symbols == ("BTCUSDT",)
    assert report.balance_usdt == "1000"
    assert len(report.warnings) == 2

    clean = await reconcile(exchange, FakePool([{"symbol": "BTCUSDT"}]))
    assert clean.warnings == ()


@pytest.mark.asyncio
async def test_reconcile_fetch_failure() -> None:
    class Boom(FakeBinance):
        async def get_position(self, symbol: str | None = None) -> Any:
            raise RuntimeError("exchange down")

    report = await reconcile(Boom(), FakePool())
    assert len(report.warnings) == 1 and "exchange down" in report.warnings[0]


class FakeGateway:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.allowed: set[str] = set()
        self.handler: Any = None

    def set_message_handler(self, handler: Any) -> None:
        self.handler = handler

    def add_allowed_user_live(self, open_id: str) -> None:
        self.allowed.add(open_id)

    async def send_text(self, text: str, receive_id: str) -> bool:
        self.sent.append((text, receive_id))
        return True


class FakeBinding:
    def __init__(self) -> None:
        self.allowed: set[str] = set()
        self.target = ""

    async def get_allowed_users(self) -> set[str]:
        return set(self.allowed)

    async def set_push_target(self, target: str) -> None:
        self.target = target

    async def add_allowed_user(self, open_id: str) -> set[str]:
        self.allowed.add(open_id)
        return set(self.allowed)

    async def get_push_target(self) -> str:
        return self.target


@pytest.mark.asyncio
async def test_feishu_runner_commands() -> None:
    gateway = FakeGateway()
    binding = FakeBinding()
    runner = FeishuRunner(gateway, FakeBrain(), binding)  # type: ignore[arg-type]
    assert await runner.handle_message("hi", "ou_1", "m1", "") == (
        "当前用户尚未绑定，请先发送 /sethome。"
    )
    bound = await runner.handle_message("/sethome", "ou_1", "m2", "chat_1")
    assert "已绑定" in (bound or "") and binding.target == "chat_1"
    assert await runner.handle_message("/ping", "ou_1", "m3", "") == "pong"
    assert "/sethome" in (await runner.handle_message("/help", "ou_1", "m4", "") or "")
    scan = await runner.handle_message("/scan", "ou_1", "m5", "")
    assert scan is not None
    chat = await runner.handle_message("hello", "ou_1", "m6", "")
    assert chat is not None
    assert await runner.handle_message("  ", "ou_1", "m7", "") is None


@pytest.mark.asyncio
async def test_feishu_notifier_levels_and_drop() -> None:
    gateway = FakeGateway()
    notifier = FeishuNotifier(gateway, lambda: _target("chat_1"))
    await notifier.send(Level.INFO, "hello", "body")
    await notifier.send(Level.CRITICAL, "boom")
    assert gateway.sent[0][0] == "hello\nbody"
    assert gateway.sent[1][0].startswith("🚨 ")
    quiet = FeishuNotifier(gateway, lambda: _target(""))
    await quiet.send(Level.INFO, "dropped")  # no target -> dropped, no raise
    assert len(gateway.sent) == 2


async def _target(value: str) -> str:
    return value


def test_feishu_config_validation_and_repr() -> None:
    config = FeishuConfig("id", "secret", allowed_users={"ou_1"})
    assert "secret" not in repr(config)
    with pytest.raises(ValueError):
        FeishuConfig("", "secret")
    with pytest.raises(ValueError):
        FeishuConfig("id", "secret", domain="nope")


@pytest.mark.asyncio
async def test_settings_store_and_binding() -> None:
    saved: dict[str, str] = {}

    class DictCursor(FakePoolConn):
        async def execute(self, sql: str, params: Any = None) -> None:
            if sql.strip().upper().startswith("INSERT") and params:
                saved[params[0]] = params[1]

        async def fetchone(self) -> Any:
            return None

    class DictPool(FakePool):
        def conn(self) -> DictCursor:
            return DictCursor([])

    store = SettingsStore(DictPool())
    await store.put("k", "v")
    assert saved == {"k": "v"}
    assert await store.get("missing") is None
    binding = FeishuConfigStore(store)
    await binding.save_credentials("id", "secret")
    assert saved["feishu_app_id"] == "id"
    assert await binding.add_allowed_user("ou_9") == {"ou_9"}


@pytest.mark.asyncio
async def test_doctor_reports_four_roads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    from sirius.doctor import doctor

    class BoomPool:
        @classmethod
        async def from_url(cls, url: str) -> BoomPool:
            raise RuntimeError("db refused")

    monkeypatch.setattr("sirius.infra.mysql.pool.MySQLPool", BoomPool, raising=False)

    class OkClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def test_connectivity(self) -> None:
            return None

        async def exchange_info(self) -> None:
            return None

        async def close(self) -> None:
            return None

    monkeypatch.setattr(
        "sirius.infra.binance.rest.BinanceFuturesRestClient",
        OkClient,
        raising=False,
    )

    class FakeModels:
        async def list(self) -> list[object]:
            return []

    class FakeOpenAI:
        def __init__(self, **kwargs: object) -> None:
            self.models = FakeModels()

        async def close(self) -> None:
            return None

    fake_openai = types.ModuleType("openai")
    fake_openai.AsyncOpenAI = FakeOpenAI  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openai", fake_openai)

    results = await doctor(_settings())
    assert [r.name for r in results] == ["db", "binance", "llm", "feishu"]
    assert [r.ok for r in results] == [False, True, True, False]


def _settings() -> Settings:
    provider = LlmProviderConfig(name="primary", model="gpt-4o-mini", api_key="sk")
    return Settings(
        mysql_url="mysql://u:p@127.0.0.1:3306/sirius",
        binance=BinanceConfig(api_key="k", api_secret="s"),
        llm_providers=(provider,),
        sync=SyncConfig(symbols=("ALL",)),
        schedule=ScheduleConfig(
            scan_interval_s=3600.0,
            manage_interval_s=1800.0,
            sync_interval_s=60.0,
            brain_max_steps=64,
        ),
        market=MarketConfig(),
        risk=RiskConfig(),
        kline_ttl_s={"1h": 600},
        daily_budget_usd=2.0,
    )


@pytest.mark.asyncio
async def test_runtime_registers_five_jobs_and_runs() -> None:
    from sirius.application.runtime import SiriusRuntime

    settings = _settings()

    class FakeLlm:
        active_provider: str | None = None
        last_usage: None = None

        async def close(self) -> None:
            return None

    exchange = FakeBinance()
    pool = LockPool()

    runtime = SiriusRuntime(
        settings=settings,
        pool=pool,  # type: ignore[arg-type]
        binance_client=exchange,
        llm=FakeLlm(),  # type: ignore[arg-type]
        notifier=FakeNotifier(),
    )
    assert runtime.scheduler.job_names == (
        "scan",
        "manage_position",
        "manage_order",
        "sync",
        "reconcile",
    )
    # lock SQL path uses INSERT then SELECT; FakePoolConn returns None row.
    stop = asyncio.Event()
    stop.set()
    await runtime.run(stop)
    assert runtime._closed is True


@pytest.mark.asyncio
async def test_runtime_registers_overview_with_gateway() -> None:
    from sirius.application.runtime import SiriusRuntime

    class FakeLlm:
        active_provider: str | None = None
        last_usage: None = None

        async def close(self) -> None:
            return None

    runtime = SiriusRuntime(
        settings=_settings(),
        pool=LockPool(),  # type: ignore[arg-type]
        binance_client=FakeBinance(),
        llm=FakeLlm(),  # type: ignore[arg-type]
        notifier=FakeNotifier(),
        feishu_gateway=object(),
    )
    assert runtime.scheduler.job_names == (
        "scan",
        "manage_position",
        "manage_order",
        "overview",
        "sync",
        "reconcile",
    )


@pytest.mark.asyncio
async def test_runtime_lock_failure_closes_resources() -> None:
    from sirius.application.runtime import SiriusRuntime

    class FakeLlm:
        active_provider: str | None = None
        last_usage: None = None
        closed = False

        async def close(self) -> None:
            FakeLlm.closed = True

    pool = LockPool()

    async def other_holder() -> Any:
        return {"value": "other-instance"}

    pool.cursor_obj.fetchone = other_holder  # type: ignore[method-assign]
    runtime = SiriusRuntime(
        settings=_settings(),
        pool=pool,  # type: ignore[arg-type]
        binance_client=FakeBinance(),
        llm=FakeLlm(),  # type: ignore[arg-type]
        notifier=FakeNotifier(),
    )
    with pytest.raises(RuntimeError, match="another Sirius instance"):
        await runtime.run(asyncio.Event())
    assert runtime._closed is True
    assert FakeLlm.closed is True


@pytest.mark.asyncio
async def test_runtime_tick_failure_alerts_once_per_hour() -> None:
    from sirius.application.runtime import SiriusRuntime

    class FakeLlm:
        active_provider: str | None = None
        last_usage: None = None

        async def close(self) -> None:
            return None

    notifier = FakeNotifier()
    runtime = SiriusRuntime(
        settings=_settings(),
        pool=LockPool(),  # type: ignore[arg-type]
        binance_client=FakeBinance(),
        llm=FakeLlm(),  # type: ignore[arg-type]
        notifier=notifier,
    )

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("llm quota dead")

    runtime.jobs.run = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="llm quota dead"):
        await runtime._scan_tick()
    assert len(notifier.sent) == 1
    assert notifier.sent[0].level == Level.WARN
    assert "scan" in notifier.sent[0].title
    # Throttled: immediate repeat stays silent but still raises.
    with pytest.raises(RuntimeError, match="llm quota dead"):
        await runtime._scan_tick()
    assert len(notifier.sent) == 1
    # Other tasks alert independently.
    with pytest.raises(RuntimeError, match="llm quota dead"):
        await runtime._manage_orders_tick()
    assert len(notifier.sent) == 2
    assert "manage_order" in notifier.sent[1].title
