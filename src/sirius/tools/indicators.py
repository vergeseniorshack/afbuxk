"""Pure indicator series (no IO; data only, never trade conclusions).

Ported from the sirius-1 batch calculator: Wilder RSI(14), ATR(14),
BOLL(20, 2), EMA(20), MACD(12, 26, 9), OBV. Zone/position labels are
factual annotations for the LLM, not signals.
"""

from __future__ import annotations

import math
from typing import Any

RSI_PERIOD = 14
ATR_PERIOD = 14
BOLL_PERIOD = 20
BOLL_MULT = 2.0
EMA_PERIOD = 20
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9


def ema_full(prices: list[float], period: int) -> list[float]:
    """Full EMA series (seeded at the first price)."""
    if not prices or period <= 0:
        return []
    factor = 2 / (period + 1)
    out = [prices[0]]
    for price in prices[1:]:
        out.append(price * factor + out[-1] * (1 - factor))
    return out


def rsi_series(prices: list[float], period: int, keep: int) -> list[float]:
    """Wilder RSI series, last ``keep`` non-None values."""
    if len(prices) < period + 1 or keep <= 0:
        return []
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out: list[float] = [_rsi_value(avg_gain, avg_loss)]
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out.append(_rsi_value(avg_gain, avg_loss))
    return out[-keep:]


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0
    return round(100 - (100 / (1 + avg_gain / avg_loss)), 2)


def atr_series(klines: list[list[Any]], period: int, keep: int) -> list[dict[str, Any]]:
    """Wilder ATR series with percent-of-close, last ``keep`` points."""
    true_ranges: list[float] = []
    for i, row in enumerate(klines):
        try:
            high = float(row[2])
            low = float(row[3])
            prev = float(klines[i - 1][4]) if i > 0 else float(row[4])
        except (IndexError, TypeError, ValueError):
            continue
        true_ranges.append(max(high - low, abs(high - prev), abs(low - prev)))
    if len(true_ranges) < period or keep <= 0:
        return []
    out: list[dict[str, Any]] = []
    atr = sum(true_ranges[:period]) / period
    out.append(_atr_point(atr, klines[period - 1][4]))
    for i in range(period, len(true_ranges)):
        atr = (atr * (period - 1) + true_ranges[i]) / period
        out.append(_atr_point(atr, klines[i][4] if i < len(klines) else 0))
    return out[-keep:]


def _atr_point(atr: float, close: Any) -> dict[str, Any]:
    try:
        close_f = float(close)
    except (TypeError, ValueError):
        close_f = 0.0
    pct = round(atr / close_f * 100, 4) if close_f else None
    return {"atr": round(atr, 8), "atr_pct": pct}


def boll_series(
    prices: list[float], period: int, mult: float, keep: int
) -> list[dict[str, Any]]:
    """Bollinger series with bandwidth and position label."""
    out: list[dict[str, Any]] = []
    if keep <= 0:
        return out
    for i in range(period - 1, len(prices)):
        window = prices[i - period + 1 : i + 1]
        middle = sum(window) / period
        variance = sum((x - middle) ** 2 for x in window) / period
        std = math.sqrt(variance)
        upper = middle + mult * std
        lower = middle - mult * std
        bandwidth = (upper - lower) / middle * 100 if middle else None
        last = window[-1]
        if last > upper:
            position = "ABOVE_UPPER"
        elif last < lower:
            position = "BELOW_LOWER"
        else:
            position = "WITHIN_BAND"
        out.append(
            {
                "upper": round(upper, 8),
                "middle": round(middle, 8),
                "lower": round(lower, 8),
                "bandwidth": round(bandwidth, 4) if bandwidth else None,
                "position": position,
            }
        )
    return out[-keep:]


def ema_series(prices: list[float], period: int, keep: int) -> list[float]:
    return [round(v, 8) for v in ema_full(prices, period)[-keep:]] if keep > 0 else []


def macd_triple(
    prices: list[float], keep: int
) -> tuple[list[float], list[float], list[float]]:
    """Return ``(dif, dea, hist)`` tails aligned to the last ``keep``."""
    if keep <= 0:
        return [], [], []
    fast = ema_full(prices, MACD_FAST)
    slow = ema_full(prices, MACD_SLOW)
    if not fast or not slow:
        return [], [], []
    if len(fast) < len(slow):
        fast = [0.0] * (len(slow) - len(fast)) + fast
    dif = [round(a - b, 8) for a, b in zip(fast[-len(slow) :], slow)]
    dea = ema_full(dif, MACD_SIGNAL)
    hist = (
        [
            round(d - dea[i], 8) if i < len(dea) else 0.0
            for i, d in enumerate(dif[-len(dea) :])
        ]
        if dea
        else []
    )
    return dif[-keep:], dea[-keep:], hist[-keep:]


def obv_series(prices: list[float], volumes: list[float], keep: int) -> list[float]:
    """On-balance-volume series, last ``keep`` points."""
    if keep <= 0:
        return []
    out: list[float] = [0.0]
    balance = 0.0
    for i in range(1, len(prices)):
        volume = volumes[i] if i < len(volumes) else 0.0
        if prices[i] > prices[i - 1]:
            balance += volume
        elif prices[i] < prices[i - 1]:
            balance -= volume
        out.append(round(balance, 2))
    return out[-keep:]


def rsi_zone(latest: float | None) -> str | None:
    if latest is None:
        return None
    if latest >= 70:
        return "OVERBOUGHT"
    if latest <= 30:
        return "OVERSOLD"
    return "NEUTRAL"


def calc_all(
    closes: list[float],
    volumes: list[float],
    klines: list[list[Any]],
    keep: int,
) -> dict[str, Any]:
    """Batch indicator snapshot for one symbol/interval (bounded tails)."""
    if keep < 10 or keep > 100:
        raise ValueError("keep must be between 10 and 100")
    if not closes:
        raise ValueError("closes must not be empty")
    rsi_vals = rsi_series(closes, RSI_PERIOD, keep)
    atr_vals = atr_series(klines, ATR_PERIOD, keep)
    boll_vals = boll_series(closes, BOLL_PERIOD, BOLL_MULT, keep)
    ema_vals = ema_series(closes, EMA_PERIOD, keep)
    dif, dea, hist = macd_triple(closes, keep)
    obv_vals = obv_series(closes, volumes, keep)
    closes_tail = [round(v, 8) for v in closes[-keep:]]
    latest_rsi = rsi_vals[-1] if rsi_vals else None
    latest_ema = ema_vals[-1] if ema_vals else None
    if closes_tail and latest_ema is not None:
        ema_pos = "ABOVE" if closes_tail[-1] > latest_ema else "BELOW"
    else:
        ema_pos = None
    return {
        "closes": closes_tail,
        "rsi": {"values": rsi_vals, "latest": latest_rsi, "zone": rsi_zone(latest_rsi)},
        "atr": {"values": atr_vals, "latest": atr_vals[-1] if atr_vals else None},
        "boll": {
            "values": boll_vals,
            "latest": boll_vals[-1] if boll_vals else None,
        },
        "ema": {"values": ema_vals, "latest": latest_ema, "position": ema_pos},
        "macd": {"dif": dif, "dea": dea, "hist": hist},
        "obv": {"values": obv_vals, "latest": obv_vals[-1] if obv_vals else None},
    }
