"""Composition root: build every dependency from Settings and run the loop."""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
from typing import Any
from uuid import uuid4

from sirius.brain import BrainLoop, BrainResult
from sirius.core.config import Settings
from sirius.core.logging import trace_id_ctx
from sirius.db.settings_store import SettingsStore
from sirius.infra.binance.rest import BinanceFuturesRestClient
from sirius.infra.mysql.pool import MySQLPool
from sirius.llm.budget import BudgetCounter, estimate_cost_usd
from sirius.llm.failover import FailoverLlmClient
from sirius.notify.base import AggregatingNotifier, FakeNotifier, Level, Notifier
from sirius.notify.config import FeishuConfig, FeishuConfigStore
from sirius.notify.feishu import FeishuNotifier
from sirius.notify.gateway import FeishuGateway
from sirius.notify.overview import push_overview
from sirius.notify.runner import FeishuRunner
from sirius.scheduler.runner import Scheduler, delay_to_minute_grid
from sirius.sync.service import BinanceSyncService
from sirius.sync.store import MySQLSyncStore
from sirius.tools import IdGenerator, ToolDeps
from sirius.tools.kline_cache import KlineCache

from .jobs import BusinessTaskRunner, ManagementResult
from .protection import ProtectionWatcher
from .reconcile import reconcile

logger = logging.getLogger(__name__)

INSTANCE_LOCK_KEY = "instance_lock"
INSTANCE_LOCK_STALE_MINUTES = 10
# Tick failures alert at most this often per task: a dead LLM backend must
# page loudly, not once per 10-minute tick for days.
FAILURE_ALERT_THROTTLE_S = 3600.0


class SiriusRuntime:
    """Own all dependencies; the only place that constructs them."""

    def __init__(
        self,
        *,
        settings: Settings,
        pool: MySQLPool,
        binance_client: Any,
        llm: FailoverLlmClient,
        notifier: Notifier,
        feishu_gateway: Any | None = None,
        feishu_runner: Any | None = None,
    ) -> None:
        self.settings = settings
        self.pool = pool
        self.binance_client = binance_client
        self.llm = llm
        self.notifier = notifier
        self.feishu_gateway = feishu_gateway
        self.feishu_runner = feishu_runner
        self.store = MySQLSyncStore(pool)
        self.settings_store = SettingsStore(pool)
        self.budget = BudgetCounter(settings.daily_budget_usd)
        self.cache = KlineCache(self._fetch_klines, ttl_s=settings.kline_ttl_s)
        self.deps = ToolDeps(
            client=binance_client,
            cache=self.cache,
            ids=IdGenerator(),
            min_avg_trade_value_usd=settings.market.min_avg_trade_value_usd,
            risk=settings.risk,
            history=self.store,
            tradfi_enabled=settings.market.tradfi_enabled,
        )
        self.brain = BrainLoop(
            llm,
            max_steps=settings.schedule.brain_max_steps,
            risk=settings.risk,
            deps=self.deps,
        )
        self.jobs = BusinessTaskRunner(self.brain, self.deps)
        self.protection = ProtectionWatcher(
            config=settings.binance,
            deps=self.deps,
            notifier=notifier,
            push_card=self._push_protection_card,
        )
        self.sync_service = BinanceSyncService(
            binance_client, self.store, settings.sync
        )
        self.scheduler = Scheduler()
        self._closed = False
        self._lock_holder: str | None = None
        self._failure_alerts: dict[str, float] = {}
        self._register_jobs()

    async def _fetch_klines(self, symbol: str, interval: str, limit: int) -> Any:
        return await self.binance_client.klines(symbol, interval, limit=limit)

    @classmethod
    async def from_settings(cls, settings: Settings) -> SiriusRuntime:
        pool = await MySQLPool.from_url(settings.mysql_url)
        try:
            binance_client = BinanceFuturesRestClient(settings.binance)
            llm = FailoverLlmClient.from_settings(settings)
            settings_store = SettingsStore(pool)
            binding = FeishuConfigStore(settings_store)
            app_id = await binding.get_app_id()
            app_secret = await binding.get_app_secret()
            gateway: FeishuGateway | None = None
            runner: FeishuRunner | None = None
            notifier: Notifier = FakeNotifier()
            if app_id and app_secret:
                config = FeishuConfig(
                    app_id,
                    app_secret,
                    domain=await binding.get_domain(),
                    allowed_users=await binding.get_allowed_users(),
                )
                gateway = FeishuGateway(
                    app_id=config.app_id,
                    app_secret=config.app_secret,
                    domain=config.domain,
                    allowed_users=set(config.allowed_users),
                )
                notifier = AggregatingNotifier(
                    FeishuNotifier(gateway, binding.get_push_target)
                )
            runtime = cls(
                settings=settings,
                pool=pool,
                binance_client=binance_client,
                llm=llm,
                notifier=notifier,
                feishu_gateway=gateway,
            )
            if gateway is not None:
                runner = FeishuRunner(gateway, runtime.brain, binding)
                runtime.feishu_runner = runner
            return runtime
        except BaseException:
            await pool.close()
            raise

    def _register_jobs(self) -> None:
        # 10-minute wall-clock grids (offsets stagger load across the hour):
        # scan :05/:15/..., positions :00/:10/..., orders :02/:12/...,
        # overview :08/:18/....
        schedule = self.settings.schedule
        if schedule.scan_enabled:
            self.scheduler.register(
                "scan",
                schedule.scan_interval_s,
                self._scan_tick,
                initial_delay_s=delay_to_minute_grid(5),
            )
        if schedule.manage_enabled:
            self.scheduler.register(
                "manage_position",
                schedule.manage_interval_s,
                self._manage_positions_tick,
                initial_delay_s=delay_to_minute_grid(0),
            )
            self.scheduler.register(
                "manage_order",
                schedule.manage_interval_s,
                self._manage_orders_tick,
                initial_delay_s=delay_to_minute_grid(2),
            )
        if schedule.overview_enabled and self.feishu_gateway is not None:
            self.scheduler.register(
                "overview",
                600.0,
                self._overview_tick,
                initial_delay_s=delay_to_minute_grid(8),
            )
        if schedule.sync_enabled:
            self.scheduler.register("sync", schedule.sync_interval_s, self._sync_tick)
        if schedule.reconcile_enabled:
            self.scheduler.register(
                "reconcile", 1800.0, self._reconcile_tick, initial_delay_s=300
            )

    def _guard_budget(self, task: str) -> bool:
        if self.budget.exhausted:
            logger.warning("budget exhausted, %s skipped", task)
            return False
        return True

    async def _scan_tick(self) -> None:
        # Routine ticks never push: WS execution cards + overview are the
        # only routine notifications. Anomalies still surface via logs and
        # the retained safety alerts (sync/reconcile/protection).
        trace_id_ctx.set(uuid4().hex[:8])
        if not self._guard_budget("scan"):
            return
        try:
            result = await self.jobs.run("scan")
        except Exception as exc:
            await self._alert_tick_failure("scan", exc)
            raise
        assert isinstance(result, BrainResult), f"scan returned {type(result)}"
        self._charge_llm(result)
        logger.info("scan done steps=%s reason=%s", result.steps, result.reason)

    async def _alert_tick_failure(self, task: str, exc: BaseException) -> None:
        """Feishu WARN on tick failure, throttled: loud once, then hourly."""
        now = monotonic()
        if now - self._failure_alerts.get(task, 0.0) < FAILURE_ALERT_THROTTLE_S:
            return
        self._failure_alerts[task] = now
        try:
            await self.notifier.send(
                Level.WARN,
                f"⚠️ {task}失败",
                str(exc)[:300] or exc.__class__.__name__,
                dedup_key=f"{task}-failed",
            )
        except Exception as notify_exc:
            logger.debug("failure alert notify failed: %s", notify_exc)

    async def _send_card_or_text(
        self,
        card: dict[str, Any],
        *,
        level: Level,
        title: str,
        body: str,
        dedup_key: str,
    ) -> None:
        """Prefer the rich card (same family as 账户总览); text as fallback."""
        if self.feishu_gateway is not None:
            try:
                target = await FeishuConfigStore(self.settings_store).get_push_target()
            except Exception:
                target = ""
            if target:
                try:
                    if await self.feishu_gateway.send_card(card, target):
                        return
                except Exception:
                    logger.exception("feishu card send failed, fallback to text")
        await self.notifier.send(level, title, body, dedup_key=dedup_key)

    async def _manage_positions_tick(self) -> None:
        await self._manage_tick("manage_position")

    async def _manage_tick(self, task: str) -> None:
        trace_id_ctx.set(uuid4().hex[:8])
        if not self._guard_budget(task):
            return
        try:
            result = await self.jobs.run(task)
        except Exception as exc:
            await self._alert_tick_failure(task, exc)
            raise
        if not isinstance(result, ManagementResult):
            logger.warning("%s unexpected result %s", task, type(result))
            return
        logger.info(
            "%s done symbols=%s errors=%s",
            task,
            len(result.symbols),
            len(result.errors),
        )

    async def _manage_orders_tick(self) -> None:
        await self._manage_tick("manage_order")

    async def _push_protection_card(
        self,
        card: dict[str, Any],
        level: Level,
        title: str,
        body: str,
        dedup_key: str,
    ) -> None:
        """WS execution confirmations ride the same card channel as ticks."""
        await self._send_card_or_text(
            card, level=level, title=title, body=body, dedup_key=dedup_key
        )

    async def _overview_tick(self) -> None:
        trace_id_ctx.set(uuid4().hex[:8])
        if self.feishu_gateway is None:
            return
        target = await FeishuConfigStore(self.settings_store).get_push_target()
        if not target:
            logger.info("overview skipped (no push target)")
            return
        ok = await push_overview(self.binance_client, self.feishu_gateway, target)
        logger.info("overview pushed ok=%s", ok)

    async def _sync_tick(self) -> None:
        trace_id_ctx.set(uuid4().hex[:8])
        try:
            summary = await self.sync_service.sync_once()
            await self._heartbeat_lock()
            logger.info(
                "sync done window=%s counts=%s", summary.window_end_ms, summary.counts
            )
        except Exception:
            logger.exception("sync failed")
            await self.notifier.send(Level.WARN, "⚠️ 数据同步失败", "", dedup_key="sync")

    async def _reconcile_tick(self) -> None:
        trace_id_ctx.set(uuid4().hex[:8])
        report = await reconcile(self.binance_client, self.pool)
        if report.warnings:
            await self.notifier.send(
                Level.CRITICAL,
                f"🚨 对账差异 {len(report.warnings)} 项",
                "\n".join(report.warnings),
            )

    def _charge_llm(self, result: BrainResult) -> None:
        """Add the last call cost to the daily budget (best-effort)."""
        _ = result
        usage = self.llm.last_usage
        if usage is None:
            return
        self.budget.add(
            estimate_cost_usd(
                self._active_model, usage.prompt_tokens, usage.completion_tokens
            )
        )

    @property
    def _active_model(self) -> str:
        for provider in self.settings.llm_providers:
            if provider.name == self.llm.active_provider:
                return provider.model
        return self.settings.llm_providers[0].model

    async def _acquire_instance_lock(self, holder: str) -> bool:
        async with self.pool.conn() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    "INSERT INTO settings (`key`, `value`) VALUES (%s, %s) "
                    "AS new_row ON DUPLICATE KEY UPDATE "
                    "`value`=IF(settings.updated_at < "
                    f"NOW(3) - INTERVAL {INSTANCE_LOCK_STALE_MINUTES} MINUTE, "
                    "new_row.`value`, settings.`value`), "
                    "updated_at=IF(settings.updated_at < "
                    f"NOW(3) - INTERVAL {INSTANCE_LOCK_STALE_MINUTES} MINUTE, "
                    "CURRENT_TIMESTAMP(3), settings.updated_at)",
                    (INSTANCE_LOCK_KEY, holder),
                )
                await cursor.execute(
                    "SELECT `value` FROM settings WHERE `key`=%s",
                    (INSTANCE_LOCK_KEY,),
                )
                row = await cursor.fetchone()
            await connection.commit()
        value = row["value"] if isinstance(row, dict) else row[0]
        return str(value) == holder

    async def _heartbeat_lock(self) -> None:
        async with self.pool.conn() as connection:
            try:
                async with connection.cursor() as cursor:
                    await cursor.execute(
                        "UPDATE settings SET updated_at=CURRENT_TIMESTAMP(3) "
                        "WHERE `key`=%s",
                        (INSTANCE_LOCK_KEY,),
                    )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        stop_event = stop_event if stop_event is not None else asyncio.Event()
        holder = uuid4().hex
        if not await self._acquire_instance_lock(holder):
            await self.close()
            raise RuntimeError("another Sirius instance holds the lock")
        self._lock_holder = holder
        watcher_task: asyncio.Task[None] | None = None
        try:
            if self.feishu_gateway is not None:
                await self.feishu_gateway.start()
            self.scheduler.start()
            if self.settings.schedule.protection_enabled:
                watcher_task = asyncio.create_task(
                    self.protection.run(stop_event), name="protection"
                )
            await self._sync_tick()
            await self._reconcile_tick()
            await stop_event.wait()
        finally:
            if watcher_task is not None:
                watcher_task.cancel()
                try:
                    await watcher_task
                except (asyncio.CancelledError, Exception):
                    pass
            if self.feishu_gateway is not None:
                await self.feishu_gateway.stop()
            await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._release_instance_lock()
        await self.scheduler.shutdown()
        await self.llm.close()
        await self.binance_client.close()
        await self.pool.close()

    async def _release_instance_lock(self) -> None:
        holder = self._lock_holder
        if not holder:
            return
        self._lock_holder = None
        try:
            async with self.pool.conn() as connection:
                try:
                    async with connection.cursor() as cursor:
                        await cursor.execute(
                            "DELETE FROM settings WHERE `key`=%s AND `value`=%s",
                            (INSTANCE_LOCK_KEY, holder),
                        )
                    await connection.commit()
                except BaseException:
                    await connection.rollback()
        except Exception:
            logger.warning("instance lock release failed", exc_info=True)
