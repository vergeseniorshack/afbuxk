# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Tests for tools.indicators (pure) and tools.kline_cache (Fake fetch)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from sirius.tools import indicators as ind
from sirius.tools.kline_cache import KlineCache, normalize_rows


def _rising(n: int, start: float = 100.0, step: float = 1.0) -> list[float]:
    return [start + i * step for i in range(n)]


def _klines_from_closes(closes: list[float]) -> list[list[Any]]:
    return [[i, c - 1, c + 1, c - 2, c, 10.0] for i, c in enumerate(closes)]


def test_rsi_bounds_and_zones() -> None:
    rising = ind.rsi_series(_rising(60), 14, 30)
    assert len(rising) == 30
    assert all(v == 100.0 for v in rising)
    falling = ind.rsi_series(_rising(60, start=200.0, step=-1.0), 14, 30)
    assert all(v <= 0.01 for v in falling)
    flat = ind.rsi_series([50.0] * 60, 14, 10)
    assert flat == [100.0] * 10
    assert ind.rsi_zone(75.0) == "OVERBOUGHT"
    assert ind.rsi_zone(25.0) == "OVERSOLD"
    assert ind.rsi_zone(50.0) == "NEUTRAL"
    assert ind.rsi_zone(None) is None
    assert ind.rsi_series([1.0, 2.0], 14, 10) == []


def test_ema_macd_obv_boll_atr_shapes() -> None:
    closes = _rising(120)
    vols = [10.0] * 120
    klines = _klines_from_closes(closes)
    assert ind.ema_series(closes, 20, 30)[-1] == pytest.approx(closes[-1], abs=20)
    assert ind.ema_series([42.0] * 30, 5, 10) == [42.0] * 10
    dif, dea, hist = ind.macd_triple(closes, 30)
    assert (len(dif), len(dea), len(hist)) == (30, 30, 30)
    assert all(h > 0 for h in hist[-5:])  # steady uptrend
    assert ind.macd_triple(closes, 0) == ([], [], [])
    obv = ind.obv_series(closes, vols, 30)
    assert len(obv) == 30 and obv[-1] > obv[0]
    boll = ind.boll_series(closes, 20, 2.0, 30)
    assert len(boll) == 30 and boll[-1]["position"] == "WITHIN_BAND"
    atr = ind.atr_series(klines, 14, 30)
    assert len(atr) == 30 and (atr[-1]["atr"] or 0) > 0
    assert ind.atr_series([[1]], 14, 10) == []
    assert ind.boll_series(closes, 20, 2.0, 0) == []
    assert ind.obv_series(closes, vols, 0) == []


def test_calc_all_snapshot_and_bounds() -> None:
    closes = _rising(160)
    snapshot = ind.calc_all(closes, [5.0] * 160, _klines_from_closes(closes), 50)
    assert len(snapshot["closes"]) == 50
    assert snapshot["rsi"]["zone"] == "OVERBOUGHT"
    assert snapshot["ema"]["position"] in ("ABOVE", "BELOW")
    assert snapshot["macd"]["dif"][-1] > 0
    with pytest.raises(ValueError):
        ind.calc_all(closes, [5.0] * 160, _klines_from_closes(closes), 5)
    with pytest.raises(ValueError):
        ind.calc_all([], [], [], 50)


def test_normalize_rows_list_and_dict() -> None:
    data = normalize_rows(
        [
            [0, "1", "2", "0.5", "1.5", "10"],
            {"open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "7"},
            "garbage",
            [0, "bad"],
        ]
    )
    assert data.closes == (1.5, 1.5)
    assert data.volumes == (10.0, 7.0)
    assert len(data.rows) == 2


def _fake_fetch(rows: list[list[Any]], calls: list[int]):
    async def fetch(symbol: str, interval: str, limit: int) -> list[list[Any]]:
        calls.append(limit)
        return rows

    return fetch


@pytest.mark.asyncio
async def test_cache_hit_no_refetch() -> None:
    calls: list[int] = []
    cache = KlineCache(_fake_fetch(_klines_from_closes(_rising(200)), calls))
    first = await cache.get("BTCUSDT", "1h", 50)
    second = await cache.get("btcusdt", "1h", 50)
    assert calls == [160]
    assert second is first
    assert cache.hit_rate == 0.5
    assert len(first.closes) == 200


@pytest.mark.asyncio
async def test_cache_refetch_when_stale_or_short() -> None:
    calls: list[int] = []
    now = [1000.0]
    cache = KlineCache(
        _fake_fetch(_klines_from_closes(_rising(200)), calls),
        ttl_s={"1h": 10},
        now=lambda: now[0],
    )
    await cache.get("BTCUSDT", "1h", 50)
    await cache.get("BTCUSDT", "1h", 50)
    assert calls == [160]
    now[0] += 11.0  # stale
    await cache.get("BTCUSDT", "1h", 50)
    assert calls == [160, 160]
    await cache.get("BTCUSDT", "1h", 500)  # need exceeds cached window
    assert calls[-1] == 540


@pytest.mark.asyncio
async def test_cache_single_flight_and_validation() -> None:
    calls: list[int] = []

    async def slow_fetch(symbol: str, interval: str, limit: int) -> list[list[Any]]:
        calls.append(limit)
        await asyncio.sleep(0.02)
        return _klines_from_closes(_rising(200))

    cache = KlineCache(slow_fetch)
    results = await asyncio.gather(*[cache.get("BTCUSDT", "1h", 50) for _ in range(5)])
    assert calls == [160]
    assert all(r is results[0] for r in results)
    other = await cache.get("ETHUSDT", "1h", 50)
    assert other is not results[0]
    with pytest.raises(ValueError):
        await cache.get(" ", "1h", 10)
    with pytest.raises(ValueError):
        await cache.get("BTCUSDT", "", 10)
    with pytest.raises(ValueError):
        await cache.get("BTCUSDT", "1h", 0)
    with pytest.raises(ValueError):
        KlineCache(slow_fetch, fetch_limit=0)
    with pytest.raises(ValueError):
        KlineCache(slow_fetch, ttl_s={"1h": -1})
