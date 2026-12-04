# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Backtest v2: trend sleeve + range sleeve (mechanical-box proxy).

Question under test: user's proposal — AI draws boxes / classifies regime,
rules execute: fade the box in chop, pyramid a core position in trend.
Here boxes are mechanical (50-bar Donchian); if the mechanical skeleton is
positive, AI-drawn boxes (swings/volume/round numbers) should improve it.
If it is hopeless, AI cannot save it.

Configs (same data, same costs):
  A: v1 baseline (EMA regime, adds on, trail 3ATR, no TP)
  B: A + ADX(14) > 20 gate for new trend entries/adds
  C: B + pyramid OFF (does rolling earn or lose?)
  D: C + half take-profit at +2R, trail the rest (does banking fix give-back?)
  E: C + range sleeve (box fade, 0.25% risk, TP at box mid)
  F: D + range sleeve (full user proposal)

Range sleeve rules (4h, closed bars only):
  Box = 50-bar Donchian high/low; valid when height > 2*ATR and ADX < 20.
  Fade LONG: bar low <= box_low + 0.1*ATR -> buy close,
    stop = box_low - 0.5*ATR, TP = box mid. Mirror SHORT.
  One range unit per direction per symbol; no pyramid, no trail.
  Breakout (close beyond box edge -/+ 0.2*ATR) closes range units at close.
Costs: 0.05% taker per side on fill notional.

Usage: .venv/bin/python scripts/backtest_trend.py
Read-only public klines, no keys, writes nothing to the DB.
"""

from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass

KLINES_URL = "https://fapi.binance.com/fapi/v1/klines"
SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "ENAUSDT",
           "ATOMUSDT", "WLDUSDT", "HYPEUSDT", "BNBUSDT", "DOGEUSDT",
           "ADAUSDT", "AVAXUSDT", "LINKUSDT", "NEARUSDT", "SUIUSDT",
           "ARBUSDT", "TAOUSDT", "AAVEUSDT"]
INTERVAL = "4h"
LIMIT = 1500
MOM_BARS = 90
MOM_GATE = 0.20
START_EQUITY = 4900.0
RISK_PCT = 0.005
RANGE_RISK_PCT = 0.0025
STOP_ATR = 2.0
BREAKOUT_STOP_ATR = 2.5
TRAIL_ATR = 3.0
MAX_ADDS = 2
MIN_BARS_BETWEEN_ADDS = 3
FEE_RATE = 0.0005
ADX_GATE = 20.0
BOX_BARS = 50
BOX_MIN_HEIGHT_ATR = 2.0
T0_MIN_HEIGHT_ATR = 4.0
T0_RISK_PCT = 0.0015
DRIFT_MAX_BOX_FRAC = 0.5
MAX_NOTIONAL_EQUITY_MULT = 2.0


def fetch_klines(symbol: str, interval: str = INTERVAL,
                 start_ms: int | None = None, limit: int = LIMIT,
                 retries: int = 3) -> list[list]:
    url = f"{KLINES_URL}?symbol={symbol}&interval={interval}&limit={limit}"
    if start_ms is not None:
        url += f"&startTime={start_ms}"
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "sirius-backtest/2"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except Exception as exc:  # network hiccup on big pages: retry
            last = exc
            time.sleep(1.0 + attempt)
    raise RuntimeError(f"fetch failed {symbol} {interval}: {last}")


def fetch_1h_full(symbol: str, start_ms: int) -> list[list]:
    out: list[list] = []
    cursor: int | None = start_ms
    while True:
        page = fetch_klines(symbol, "1h", cursor, 1000)
        if not page:
            break
        # drop overlap row if the exchange includes it
        if out and page[0][0] <= out[-1][0]:
            page = [r for r in page if r[0] > out[-1][0]]
            if not page:
                break
        out.extend(page)
        if len(page) < 1000:
            break
        cursor = page[-1][6] + 1
        time.sleep(0.2)
    return out


def ema(values: list[float], n: int) -> list[float]:
    k = 2.0 / (n + 1)
    out: list[float] = []
    e = values[0]
    for v in values:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def atr(highs: list[float], lows: list[float], closes: list[float],
        n: int = 14) -> list[float]:
    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        trs.append(max(highs[i] - lows[i],
                       abs(highs[i] - closes[i - 1]),
                       abs(lows[i] - closes[i - 1])))
    out = [sum(trs[:n]) / n]
    for t in trs[n:]:
        out.append((out[-1] * (n - 1) + t) / n)
    return [out[0]] * (n - 1) + out


def rsi(closes: list[float], n: int = 14) -> list[float]:
    gains, losses = [0.0], [0.0]
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = sum(gains[1:n + 1]) / n, sum(losses[1:n + 1]) / n
    out = [50.0] * n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + gains[i]) / n
            al = (al * (n - 1) + losses[i]) / n
        out.append(100.0 if al == 0 else 100.0 - 100.0 / (1 + ag / al))
    return out


def adx(highs: list[float], lows: list[float], closes: list[float],
        n: int = 14) -> list[float]:
    pdm, mdm = [0.0], [0.0]
    for i in range(1, len(closes)):
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    trs = [highs[0] - lows[0]]
    for i in range(1, len(closes)):
        trs.append(max(highs[i] - lows[i],
                       abs(highs[i] - closes[i - 1]),
                       abs(lows[i] - closes[i - 1])))
    atr_s = sum(trs[1:n + 1]) / n
    pdm_s = sum(pdm[1:n + 1]) / n
    mdm_s = sum(mdm[1:n + 1]) / n
    dx: list[float] = []
    for i in range(1, len(closes)):
        if i > 1:
            atr_s = (atr_s * (n - 1) + trs[i]) / n
            pdm_s = (pdm_s * (n - 1) + pdm[i]) / n
            mdm_s = (mdm_s * (n - 1) + mdm[i]) / n
        if i >= n:
            pdi = 100.0 * pdm_s / atr_s if atr_s else 0.0
            mdi = 100.0 * mdm_s / atr_s if atr_s else 0.0
            denom = pdi + mdi
            dx.append(100.0 * abs(pdi - mdi) / denom if denom else 0.0)
    out = [sum(dx[:n]) / n]
    for v in dx[n:]:
        out.append((out[-1] * (n - 1) + v) / n)
    return [0.0] * n + [out[0]] * (n - 1) + out


@dataclass
class Unit:
    sleeve: str  # "trend" | "range"
    direction: int
    entry: float
    qty: float
    stop: float
    tp: float | None
    risk_usd: float
    entry_bar: int
    peak: float = 0.0
    be_done: bool = False
    trail_on: bool = False
    tp_done: bool = False
    open_fee: float = 0.0


@dataclass
class Stats:
    wins: int = 0
    losses: int = 0
    trend_r: float = 0.0
    range_r: float = 0.0
    fees: float = 0.0
    trend_entries: int = 0
    adds: int = 0
    range_entries: int = 0


@dataclass
class Cfg:
    name: str
    adx_gate: bool
    allow_adds: bool
    half_tp: bool
    range_sleeve: bool
    drift_filter: bool = False
    t0_sleeve: bool = False
    breakout: bool = False
    loss_breaker: bool = False
    mom_gate: bool = False
    max_hold_bars: int = 0  # time stop: 0 = off, else exit at next open


def compute_4h(raw: list[list]) -> dict[str, list[float]]:
    closes = [float(r[4]) for r in raw]
    highs = [float(r[2]) for r in raw]
    lows = [float(r[3]) for r in raw]
    return {
        "opens": [float(r[1]) for r in raw],
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "e20": ema(closes, 20),
        "e50": ema(closes, 50),
        "a14": atr(highs, lows, closes),
        "r14": rsi(closes),
        "x14": adx(highs, lows, closes),
    }


def box_of(d: dict[str, list[float]], i: int) -> tuple[float, float]:
    return (max(d["highs"][i - BOX_BARS:i]),
            min(d["lows"][i - BOX_BARS:i]))


def drift_ok(d: dict[str, list[float]], i: int, bl: float, bh: float) -> bool:
    return abs(d["closes"][i] - d["closes"][i - BOX_BARS]) <= \
        DRIFT_MAX_BOX_FRAC * (bh - bl)


def backtest(raw: list[list], cfg: Cfg) -> tuple[float, Stats]:
    d = compute_4h(raw)
    opens, highs, lows, closes = d["opens"], d["highs"], d["lows"], d["closes"]
    e20, e50, a14, r14, x14 = d["e20"], d["e50"], d["a14"], d["r14"], d["x14"]
    n = len(closes)

    equity = START_EQUITY
    units: list[Unit] = []
    st = Stats()
    adds_open = 0
    range_streak = 0
    range_skip = 0
    last_add_bar = -10**9
    sd_mult = BREAKOUT_STOP_ATR if cfg.breakout else STOP_ATR

    def regime(i: int) -> int:
        if closes[i] > e50[i] and e20[i] > e50[i]:
            return 1
        if closes[i] < e50[i] and e20[i] < e50[i]:
            return -1
        return 0

    def open_fee(price: float, qty: float) -> float:
        return price * qty * FEE_RATE

    def enter(direction: int, price: float, qty: float, stop: float,
              tp: float | None, risk_usd: float, i: int, sleeve: str) -> None:
        nonlocal equity
        fee = open_fee(price, qty)
        equity -= fee
        st.fees += fee
        units.append(Unit(sleeve, direction, price, qty, stop, tp,
                          risk_usd, i, peak=price, open_fee=fee))

    def close(u: Unit, price: float, frac: float) -> None:
        nonlocal equity, range_streak, range_skip
        q = u.qty * frac
        pnl = (price - u.entry) * q * u.direction
        fee = price * q * FEE_RATE + u.open_fee * frac
        equity += pnl - fee
        st.fees += fee
        u.open_fee -= u.open_fee * frac
        # R is additive in dollars over the ORIGINAL risk base. Dividing by
        # a fractional risk on partial closes double-counts the banked half
        # (a +1R half would print +2R and the rest drifts on full risk).
        # fee already includes this fraction's share of the open-leg fee,
        # so R now reconciles with the equity walk by construction.
        r = (pnl - fee) / u.risk_usd if u.risk_usd > 0 else 0.0
        if u.sleeve == "trend":
            st.trend_r += r
        else:
            st.range_r += r
            # consecutive-loss breaker: two stopped-out fades in a row means
            # this is not a box, it is drift. Rule version of the AI veto.
            if cfg.loss_breaker:
                if r < 0:
                    range_streak += 1
                else:
                    range_streak = 0
                if range_streak >= 2:
                    range_skip = 50
                    range_streak = 0
        if r >= 0:
            st.wins += 1
        else:
            st.losses += 1
        u.qty -= q

    for i in range(max(60, BOX_BARS + 2), n):
        if range_skip > 0:
            range_skip -= 1
        rg = regime(i)
        trending = x14[i] >= ADX_GATE
        # --- box (closed bars i-BOX_BARS .. i-1) ---
        bh, bl = box_of(d, i)
        box_ok = (bh - bl) > BOX_MIN_HEIGHT_ATR * a14[i] and x14[i] < ADX_GATE
        if box_ok and cfg.drift_filter and not drift_ok(d, i, bl, bh):
            box_ok = False
        mid = (bh + bl) / 2

        # 1) manage open units (stop -> TP -> trail/half-TP -> breakout)
        for u in list(units):
            if u.sleeve == "range":
                if u.direction == 1:
                    if lows[i] <= u.stop:
                        close(u, min(u.stop, opens[i]), 1.0)
                        units.remove(u)
                        continue
                    if u.tp is not None and highs[i] >= u.tp:
                        close(u, max(u.tp, opens[i]), 1.0)
                        units.remove(u)
                        continue
                    if closes[i] < bl - 0.2 * a14[i]:
                        close(u, closes[i], 1.0)
                        units.remove(u)
                        continue
                else:
                    if highs[i] >= u.stop:
                        close(u, max(u.stop, opens[i]), 1.0)
                        units.remove(u)
                        continue
                    if u.tp is not None and lows[i] <= u.tp:
                        close(u, min(u.tp, opens[i]), 1.0)
                        units.remove(u)
                        continue
                    if closes[i] > bh + 0.2 * a14[i]:
                        close(u, closes[i], 1.0)
                        units.remove(u)
                        continue
                continue
            # time stop (swing 1-2d): expired ignition exits at next open,
            # before any stop/trail logic. Each unit ages on its own clock.
            if (cfg.max_hold_bars > 0 and u.sleeve == "trend"
                    and i - u.entry_bar >= cfg.max_hold_bars):
                close(u, opens[i], 1.0)
                units.remove(u)
                continue
            # trend sleeve
            if u.direction == 1:
                floating = (closes[i] - u.entry) * u.qty
                u.peak = max(u.peak or u.entry, highs[i])
                if not u.be_done and floating >= u.risk_usd:
                    u.stop = max(u.stop, u.entry)
                    u.be_done = True
                if cfg.half_tp and not u.tp_done and floating >= 2 * u.risk_usd:
                    close(u, closes[i], 0.5)
                    u.tp_done = True
                    u.trail_on = True
                if not u.trail_on and floating >= 2 * u.risk_usd:
                    u.trail_on = True
                if u.trail_on:
                    u.stop = max(u.stop, u.peak - TRAIL_ATR * a14[i])
                if lows[i] <= u.stop:
                    close(u, min(u.stop, opens[i]), 1.0)
                    units.remove(u)
            else:
                floating = (u.entry - closes[i]) * u.qty
                u.peak = min(u.peak or u.entry, lows[i])
                if not u.be_done and floating >= u.risk_usd:
                    u.stop = min(u.stop, u.entry)
                    u.be_done = True
                if cfg.half_tp and not u.tp_done and floating >= 2 * u.risk_usd:
                    close(u, closes[i], 0.5)
                    u.tp_done = True
                    u.trail_on = True
                if not u.trail_on and floating >= 2 * u.risk_usd:
                    u.trail_on = True
                if u.trail_on:
                    u.stop = min(u.stop, u.peak + TRAIL_ATR * a14[i])
                if highs[i] >= u.stop:
                    close(u, max(u.stop, opens[i]), 1.0)
                    units.remove(u)

        # regime flip closes opposite trend units at close
        # (skipped in breakout mode: the trail owns the exit, flip exits
        # thrash in chop)
        if rg != 0 and not cfg.breakout:
            for u in list(units):
                if u.sleeve == "trend" and u.direction != rg:
                    close(u, closes[i], 1.0)
                    units.remove(u)

        trend_units = [u for u in units if u.sleeve == "trend"]
        range_dirs = {u.direction for u in units if u.sleeve == "range"}

        # 2) pyramid add (trend sleeve)
        if (cfg.allow_adds and trend_units
                and i - last_add_bar >= MIN_BARS_BETWEEN_ADDS
                and (cfg.breakout or (rg != 0 and (not cfg.adx_gate or trending)))):
            if cfg.breakout:
                dirs = {u.direction for u in trend_units}
                same = list(trend_units) if len(dirs) == 1 else []
            else:
                same = [u for u in trend_units if u.direction == rg]
            if same and all(u.be_done for u in same) and adds_open < MAX_ADDS:
                floating_tot = sum((closes[i] - u.entry) * u.qty * u.direction
                                   for u in same)
                risk_tot = sum(u.risk_usd for u in same)
                if floating_tot >= risk_tot:
                    risk_usd = equity * RISK_PCT
                    sd = sd_mult * a14[i]
                    if sd > 0:
                        qty = risk_usd / sd
                        if same[0].direction == 1:
                            stop = closes[i] - sd
                            direction = 1
                        else:
                            stop = closes[i] + sd
                            direction = -1
                        enter(direction, closes[i], qty, stop, None,
                              risk_usd, i, "trend")
                        st.adds += 1
                        adds_open += 1
                        last_add_bar = i

        # 3) fresh trend entry when sleeve flat
        if not trend_units and (
            cfg.breakout or (rg != 0 and (not cfg.adx_gate or trending))
        ):
            if cfg.breakout:
                # Donchian breakout: buy the break up, short the break down.
                # No pullback, no regime lag: the break IS the signal.
                # Works in waterfall declines where pullbacks never come.
                sd = sd_mult * a14[i]
                if sd > 0:
                    if closes[i] > bh:
                        enter(1, closes[i], (equity * RISK_PCT) / sd,
                              closes[i] - sd, None,
                              equity * RISK_PCT, i, "trend")
                        st.trend_entries += 1
                        adds_open = 0
                        last_add_bar = i
                    elif closes[i] < bl:
                        enter(-1, closes[i], (equity * RISK_PCT) / sd,
                              closes[i] + sd, None,
                              equity * RISK_PCT, i, "trend")
                        st.trend_entries += 1
                        adds_open = 0
                        last_add_bar = i
            else:
                touched = (lows[i] <= e20[i] + 0.5 * a14[i]
                           if rg == 1 else
                           highs[i] >= e20[i] - 0.5 * a14[i])
                reclaimed = (closes[i] > e20[i] if rg == 1
                             else closes[i] < e20[i])
                rsi_ok = (r14[i] < 75 if rg == 1 else r14[i] > 25)
                if touched and reclaimed and rsi_ok:
                    risk_usd = equity * RISK_PCT
                    sd = sd_mult * a14[i]
                    if sd > 0:
                        qty = risk_usd / sd
                        stop = (closes[i] - sd if rg == 1
                                else closes[i] + sd)
                        enter(rg, closes[i], qty, stop, None,
                              risk_usd, i, "trend")
                        st.trend_entries += 1
                        adds_open = 0
                        last_add_bar = i

        # 4) range sleeve fades
        if (cfg.range_sleeve and box_ok
                and not (cfg.loss_breaker and range_skip > 0)):
            if 1 not in range_dirs and lows[i] <= bl + 0.1 * a14[i]:
                stop = bl - 0.5 * a14[i]
                sd = closes[i] - stop
                if sd >= 0.3 * a14[i]:
                    risk_usd = equity * RANGE_RISK_PCT
                    qty = risk_usd / sd
                    cap = equity * MAX_NOTIONAL_EQUITY_MULT / closes[i]
                    if qty > cap:
                        # capped size risks proportionally less: scale the
                        # recorded risk too, otherwise R is misstated.
                        risk_usd *= cap / qty
                        qty = cap
                    enter(1, closes[i], qty, stop, mid, risk_usd, i, "range")
                    st.range_entries += 1
            if -1 not in range_dirs and highs[i] >= bh - 0.1 * a14[i]:
                stop = bh + 0.5 * a14[i]
                sd = stop - closes[i]
                if sd >= 0.3 * a14[i]:
                    risk_usd = equity * RANGE_RISK_PCT
                    qty = risk_usd / sd
                    cap = equity * MAX_NOTIONAL_EQUITY_MULT / closes[i]
                    if qty > cap:
                        risk_usd *= cap / qty
                        qty = cap
                    enter(-1, closes[i], qty, stop, mid, risk_usd, i, "range")
                    st.range_entries += 1

        if not any(u.sleeve == "trend" for u in units):
            adds_open = 0

    mtm = sum((closes[-1] - u.entry) * u.qty * u.direction for u in units)
    return equity + mtm, st


def backtest_t0(raw1: list[list], raw4: list[list]) -> tuple[float, Stats]:
    """T+0 sleeve: 1h execution inside tall 4h boxes, own equity pool.

    Tall box only (height > 4*ATR4), range regime, drift filter on.
    Fade the edge, TP at the first quartile, 0.15% risk, one unit per
    direction, breakout closes everything at close.
    """
    d = compute_4h(raw4)
    ct4 = [int(r[6]) for r in raw4]
    o1 = [float(r[1]) for r in raw1]
    h1 = [float(r[2]) for r in raw1]
    l1 = [float(r[3]) for r in raw1]
    c1 = [float(r[4]) for r in raw1]
    ot1 = [int(r[0]) for r in raw1]
    n4 = len(d["closes"])

    equity = START_EQUITY
    units: list[Unit] = []
    st = Stats()
    i_ptr = BOX_BARS + 2

    def close(u: Unit, price: float) -> None:
        nonlocal equity
        pnl = (price - u.entry) * u.qty * u.direction
        fee = price * u.qty * FEE_RATE + u.open_fee
        equity += pnl - fee
        st.fees += fee
        r = (pnl - fee) / u.risk_usd if u.risk_usd > 0 else 0.0
        st.range_r += r
        if r >= 0:
            st.wins += 1
        else:
            st.losses += 1

    for j in range(len(c1)):
        while i_ptr + 1 < n4 and ct4[i_ptr + 1] <= ot1[j]:
            i_ptr += 1
        i = i_ptr
        if i < BOX_BARS + 2 or i >= n4:
            continue
        atr4, adx4 = d["a14"][i], d["x14"][i]
        bh, bl = box_of(d, i)
        box_ok = ((bh - bl) > T0_MIN_HEIGHT_ATR * atr4 and adx4 < ADX_GATE
                  and drift_ok(d, i, bl, bh))
        dirs = {u.direction for u in units}
        # manage
        for u in list(units):
            if u.direction == 1:
                if l1[j] <= u.stop:
                    close(u, min(u.stop, o1[j]))
                    units.remove(u)
                    continue
                if u.tp is not None and h1[j] >= u.tp:
                    close(u, max(u.tp, o1[j]))
                    units.remove(u)
                    continue
                if c1[j] < bl - 0.2 * atr4:
                    close(u, c1[j])
                    units.remove(u)
                    continue
            else:
                if h1[j] >= u.stop:
                    close(u, max(u.stop, o1[j]))
                    units.remove(u)
                    continue
                if u.tp is not None and l1[j] <= u.tp:
                    close(u, min(u.tp, o1[j]))
                    units.remove(u)
                    continue
                if c1[j] > bh + 0.2 * atr4:
                    close(u, c1[j])
                    units.remove(u)
                    continue
        if not box_ok:
            continue
        dirs = {u.direction for u in units}
        q1 = bl + 0.25 * (bh - bl)  # first quartile TP for longs
        q3 = bh - 0.25 * (bh - bl)  # first quartile TP for shorts
        if 1 not in dirs and l1[j] <= bl + 0.1 * atr4:
            stop = bl - 0.5 * atr4
            if c1[j] - stop >= 0.3 * atr4:
                risk_usd = equity * T0_RISK_PCT
                qty = risk_usd / (c1[j] - stop)
                cap = equity * MAX_NOTIONAL_EQUITY_MULT / c1[j]
                if qty > cap:
                    risk_usd *= cap / qty
                    qty = cap
                fee = c1[j] * qty * FEE_RATE
                equity -= fee
                st.fees += fee
                units.append(Unit("t0", 1, c1[j], qty, stop, q1,
                                  risk_usd, j, peak=c1[j], open_fee=fee))
                st.range_entries += 1
        if -1 not in dirs and h1[j] >= bh - 0.1 * atr4:
            stop = bh + 0.5 * atr4
            if stop - c1[j] >= 0.3 * atr4:
                risk_usd = equity * T0_RISK_PCT
                qty = risk_usd / (stop - c1[j])
                cap = equity * MAX_NOTIONAL_EQUITY_MULT / c1[j]
                if qty > cap:
                    risk_usd *= cap / qty
                    qty = cap
                fee = c1[j] * qty * FEE_RATE
                equity -= fee
                st.fees += fee
                units.append(Unit("t0", -1, c1[j], qty, stop, q3,
                                  risk_usd, j, peak=c1[j], open_fee=fee))
                st.range_entries += 1

    mtm = sum((c1[-1] - u.entry) * u.qty * u.direction for u in units)
    return equity + mtm, st


def backtest_1d(raw: list[list], cfg: Cfg) -> tuple[float, Stats]:
    """Daily breakout trend: K config transferred bar-for-bar, no retuning.

    Donchian-50 breakout entries (either direction), 2.5*ATR stop,
    breakeven at +1R, half take-profit at +2R, 3*ATR trail, max 2 adds
    (only when floating >= +1R blended and stops at breakeven).
    Momentum gate (pre-registered +/-20% over 90d): longs only when the
    coin is actually strong, shorts only when actually weak.
    """
    d = compute_4h(raw)
    opens, highs, lows, closes = d["opens"], d["highs"], d["lows"], d["closes"]
    a14 = d["a14"]
    n = len(closes)
    mom = [0.0] * n
    for i in range(MOM_BARS, n):
        base = closes[i - MOM_BARS]
        mom[i] = (closes[i] / base - 1.0) if base > 0 else 0.0

    equity = START_EQUITY
    units: list[Unit] = []
    st = Stats()
    adds_open = 0
    last_add_bar = -10**9

    def enter(direction: int, price: float, qty: float, stop: float,
              risk_usd: float, i: int) -> None:
        nonlocal equity
        fee = price * qty * FEE_RATE
        equity -= fee
        st.fees += fee
        units.append(Unit("trend", direction, price, qty, stop, None,
                          risk_usd, i, peak=price, open_fee=fee))

    def close(u: Unit, price: float, frac: float) -> None:
        nonlocal equity
        q = u.qty * frac
        pnl = (price - u.entry) * q * u.direction
        fee = price * q * FEE_RATE + u.open_fee * frac
        equity += pnl - fee
        st.fees += fee
        u.open_fee -= u.open_fee * frac
        r = (pnl - fee) / u.risk_usd if u.risk_usd > 0 else 0.0
        st.trend_r += r
        if r >= 0:
            st.wins += 1
        else:
            st.losses += 1
        u.qty -= q

    def mom_ok(direction: int, i: int) -> bool:
        if not cfg.mom_gate:
            return True
        return mom[i] > MOM_GATE if direction == 1 else mom[i] < -MOM_GATE

    for i in range(max(95, BOX_BARS + 2), n):
        bh, bl = box_of(d, i)
        for u in list(units):
            if u.direction == 1:
                floating = (closes[i] - u.entry) * u.qty
                u.peak = max(u.peak or u.entry, highs[i])
                if not u.be_done and floating >= u.risk_usd:
                    u.stop = max(u.stop, u.entry)
                    u.be_done = True
                if not u.tp_done and floating >= 2 * u.risk_usd:
                    close(u, closes[i], 0.5)
                    u.tp_done = True
                    u.trail_on = True
                if not u.trail_on and floating >= 2 * u.risk_usd:
                    u.trail_on = True
                if u.trail_on:
                    u.stop = max(u.stop, u.peak - TRAIL_ATR * a14[i])
                if lows[i] <= u.stop:
                    close(u, min(u.stop, opens[i]), 1.0)
                    units.remove(u)
            else:
                floating = (u.entry - closes[i]) * u.qty
                u.peak = min(u.peak or u.entry, lows[i])
                if not u.be_done and floating >= u.risk_usd:
                    u.stop = min(u.stop, u.entry)
                    u.be_done = True
                if not u.tp_done and floating >= 2 * u.risk_usd:
                    close(u, closes[i], 0.5)
                    u.tp_done = True
                    u.trail_on = True
                if not u.trail_on and floating >= 2 * u.risk_usd:
                    u.trail_on = True
                if u.trail_on:
                    u.stop = min(u.stop, u.peak + TRAIL_ATR * a14[i])
                if highs[i] >= u.stop:
                    close(u, max(u.stop, opens[i]), 1.0)
                    units.remove(u)

        if units and i - last_add_bar >= MIN_BARS_BETWEEN_ADDS:
            dirs = {u.direction for u in units}
            if len(dirs) == 1 and adds_open < MAX_ADDS:
                d0 = next(iter(dirs))
                same = [u for u in units if u.direction == d0]
                if (all(u.be_done for u in same) and mom_ok(d0, i)
                        and sum((closes[i] - u.entry) * u.qty * u.direction
                                for u in same) >= sum(u.risk_usd for u in same)):
                    risk_usd = equity * RISK_PCT
                    sd = BREAKOUT_STOP_ATR * a14[i]
                    if sd > 0:
                        qty = risk_usd / sd
                        stop = (closes[i] - sd if d0 == 1
                                else closes[i] + sd)
                        enter(d0, closes[i], qty, stop, risk_usd, i)
                        st.adds += 1
                        adds_open += 1
                        last_add_bar = i

        if not units:
            adds_open = 0
            sd = BREAKOUT_STOP_ATR * a14[i]
            if sd > 0:
                if closes[i] > bh and mom_ok(1, i):
                    risk_usd = equity * RISK_PCT
                    enter(1, closes[i], risk_usd / sd, closes[i] - sd,
                          risk_usd, i)
                    st.trend_entries += 1
                    last_add_bar = i
                elif closes[i] < bl and mom_ok(-1, i):
                    risk_usd = equity * RISK_PCT
                    enter(-1, closes[i], risk_usd / sd, closes[i] + sd,
                          risk_usd, i)
                    st.trend_entries += 1
                    last_add_bar = i

    mtm = sum((closes[-1] - u.entry) * u.qty * u.direction for u in units)
    return equity + mtm, st


def backtest_tony(raw: list[list], trail_mode: str = "atr",
                    squeeze_gate: bool = False
                    ) -> tuple[float, Stats, Stats, Stats]:
    """Tony-spec trend system (mechanical translation, choices stated):

    - BTC daily, EMA21 trend/support. Long regime = close > EMA21 and
      EMA21 rising (vs 10d ago); mirror for shorts.
    - Entries: (a) pullback touch of EMA21 + close back (顺大势逆小势);
      (b) 50d Donchian breakout, every breakout treated as real.
    - 1% risk per unit (Tony: trial 1-2%), 2.5*ATR stop at key level.
    - Pyramid (浮盈加仓): blended floating >= +1R and all stops already
      at breakeven, >= 3 bars apart, max 2 adds. Both directions here;
      long/short R is reported separately so the 只滚多 question can be
      judged on data. Adds move stops to breakeven (proxy for 新关键点).
    - Exits: NO fixed TP, NO half take-profit. Trail only:
      "atr" = peak -/+ 3*ATR, "wide" = Tony's 20% give-back from the peak
      (highest close * 0.8 for longs), both floored at breakeven.
    - squeeze_gate: breakout entries only when ATR14/close is below its
      20th percentile of the past 250d (波动率新低后的突破).
    - Deliberately NO ADX/RSI/Fib (指标安慰剂), no 头部信号 exit
      (unmechanizable), no 100% portfolio target (portfolio level).
    Returns (equity, total, long_stats, short_stats).
    """
    d = compute_4h(raw)
    opens, highs, lows, closes = d["opens"], d["highs"], d["lows"], d["closes"]
    a14 = d["a14"]
    n = len(closes)
    e21 = ema(closes, 21)
    atr_pct = [a14[i] / closes[i] if closes[i] > 0 else 0.0
               for i in range(n)]

    equity = START_EQUITY
    units: list[Unit] = []
    st = Stats()
    st_l = Stats()
    st_s = Stats()
    adds_open = 0
    last_add_bar = -10**9
    RISK = 0.01

    def enter(direction: int, price: float, qty: float, stop: float,
              risk_usd: float, i: int) -> None:
        nonlocal equity
        fee = price * qty * FEE_RATE
        equity -= fee
        st.fees += fee
        units.append(Unit("trend", direction, price, qty, stop, None,
                          risk_usd, i, peak=price, open_fee=fee))

    def close(u: Unit, price: float, frac: float) -> None:
        nonlocal equity
        q = u.qty * frac
        pnl = (price - u.entry) * q * u.direction
        fee = price * q * FEE_RATE + u.open_fee * frac
        equity += pnl - fee
        st.fees += fee
        u.open_fee -= u.open_fee * frac
        r = (pnl - fee) / u.risk_usd if u.risk_usd > 0 else 0.0
        dst = st_l if u.direction == 1 else st_s
        dst.trend_r += r
        st.trend_r += r
        if r >= 0:
            st.wins += 1
            dst.wins += 1
        else:
            st.losses += 1
            dst.losses += 1
        u.qty -= q

    for i in range(max(260, BOX_BARS + 2), n):
        bh, bl = box_of(d, i)
        rising = e21[i] > e21[i - 10]
        falling = e21[i] < e21[i - 10]
        long_reg = closes[i] > e21[i] and rising
        short_reg = closes[i] < e21[i] and falling
        if squeeze_gate:
            window = sorted(atr_pct[i - 250:i])
            squeezed = atr_pct[i] <= window[int(0.2 * len(window))]
        else:
            squeezed = True

        for u in list(units):
            if u.direction == 1:
                floating = (closes[i] - u.entry) * u.qty
                u.peak = max(u.peak or u.entry, highs[i])
                if not u.be_done and floating >= u.risk_usd:
                    u.stop = max(u.stop, u.entry)
                    u.be_done = True
                if u.trail_on or floating >= 2 * u.risk_usd:
                    u.trail_on = True
                    if trail_mode == "wide":
                        u.stop = max(u.stop, u.peak * 0.8)
                    else:
                        u.stop = max(u.stop, u.peak - TRAIL_ATR * a14[i])
                if lows[i] <= u.stop:
                    close(u, min(u.stop, opens[i]), 1.0)
                    units.remove(u)
            else:
                floating = (u.entry - closes[i]) * u.qty
                u.peak = min(u.peak or u.entry, lows[i])
                if not u.be_done and floating >= u.risk_usd:
                    u.stop = min(u.stop, u.entry)
                    u.be_done = True
                if u.trail_on or floating >= 2 * u.risk_usd:
                    u.trail_on = True
                    if trail_mode == "wide":
                        u.stop = min(u.stop, u.peak * 1.2)
                    else:
                        u.stop = min(u.stop, u.peak + TRAIL_ATR * a14[i])
                if highs[i] >= u.stop:
                    close(u, max(u.stop, opens[i]), 1.0)
                    units.remove(u)

        if units and i - last_add_bar >= MIN_BARS_BETWEEN_ADDS:
            dirs = {u.direction for u in units}
            if len(dirs) == 1:
                same = list(units)
                if (all(u.be_done for u in same) and adds_open < MAX_ADDS
                        and sum((closes[i] - u.entry) * u.qty * u.direction
                                for u in same) >= sum(u.risk_usd for u in same)):
                    risk_usd = equity * RISK
                    sd = BREAKOUT_STOP_ATR * a14[i]
                    if sd > 0:
                        d0 = next(iter(dirs))
                        qty = risk_usd / sd
                        stop = (closes[i] - sd if d0 == 1
                                else closes[i] + sd)
                        enter(d0, closes[i], qty, stop, risk_usd, i)
                        st.adds += 1
                        adds_open += 1
                        last_add_bar = i

        if not units:
            adds_open = 0
            risk_usd = equity * RISK
            sd = BREAKOUT_STOP_ATR * a14[i]
            if sd > 0:
                qty = risk_usd / sd
                if closes[i] > bh and squeezed:
                    # breakout long (squeeze gate optionally applies)
                    enter(1, closes[i], qty, closes[i] - sd, risk_usd, i)
                    st.trend_entries += 1
                    last_add_bar = i
                elif closes[i] < bl and squeezed:
                    enter(-1, closes[i], qty, closes[i] + sd, risk_usd, i)
                    st.trend_entries += 1
                    last_add_bar = i
                elif long_reg and lows[i] <= e21[i] * 1.005 \
                        and closes[i] > e21[i]:
                    # pullback to EMA21 support, close back above
                    enter(1, closes[i], qty, closes[i] - sd, risk_usd, i)
                    st.trend_entries += 1
                    last_add_bar = i
                elif short_reg and highs[i] >= e21[i] * 0.995 \
                        and closes[i] < e21[i]:
                    enter(-1, closes[i], qty, closes[i] + sd, risk_usd, i)
                    st.trend_entries += 1
                    last_add_bar = i

    mtm = sum((closes[-1] - u.entry) * u.qty * u.direction for u in units)
    return equity + mtm, st, st_l, st_s


CONFIGS = [
    Cfg("A_base", False, True, False, False),
    Cfg("B_adx", True, True, False, False),
    Cfg("C_noadd", True, False, False, False),
    Cfg("D_halfTP", True, False, True, False),
    Cfg("E_range", True, False, False, True),
    Cfg("F_full", True, False, True, True),
    Cfg("G_addTP", False, True, True, False),
    Cfg("H_all", False, True, True, True),
    Cfg("I_drift", False, True, True, True, True, False),
    Cfg("K_break", False, True, True, False, False, False, True, False),
    Cfg("L_breakfull", False, True, True, True, False, False, True, True),
    Cfg("S_swing8", False, True, True, False, False, False, True, False,
        False, 8),
    Cfg("T_swing12", False, True, True, False, False, False, True, False,
        False, 12),
]


def main() -> None:
    import os as _os
    fast = _os.getenv("BT_FAST") == "1"  # skip 4h matrix + T0 + daily
    data: dict[str, list[list]] = {}
    data1h: dict[str, list[list]] = {}
    for sym in SYMBOLS:
        try:
            data[sym] = fetch_klines(sym)
        except Exception as exc:
            print(f"{sym}: FETCH FAILED {exc}")
            continue
        time.sleep(0.3)
        if fast:
            continue
        try:
            data1h[sym] = fetch_1h_full(sym, int(data[sym][0][0]))
        except Exception as exc:
            print(f"{sym}: 1H FETCH FAILED {exc}")
        time.sleep(0.3)
    print(f"interval={INTERVAL} start_equity={START_EQUITY}")
    totals: dict[str, Stats] = {c.name: Stats() for c in CONFIGS}
    t0_total = Stats()
    t0_end_sum = 0.0
    t0_n = 0
    ends: dict[str, float] = {c.name: 0.0 for c in CONFIGS}
    n_sym = 0
    for sym, raw in data.items():
        n_sym += 1
        line = f"{sym}:"
        if not fast:
            for cfg in CONFIGS:
                end, st = backtest(raw, cfg)
                n = st.wins + st.losses
                tot_r = st.trend_r + st.range_r
                line += (f" [{cfg.name} {((end - START_EQUITY) / START_EQUITY * 100):+.1f}% "
                         f"R={tot_r:+.1f}(t{st.trend_r:+.1f}/r{st.range_r:+.1f}) "
                         f"n={n}]")
                t = totals[cfg.name]
                t.wins += st.wins
                t.losses += st.losses
                t.trend_r += st.trend_r
                t.range_r += st.range_r
                t.fees += st.fees
                ends[cfg.name] += end
        if not fast and sym in data1h and len(data1h[sym]) > 100:
            try:
                t0_end, tst = backtest_t0(data1h[sym], raw)
                n = tst.wins + tst.losses
                line += (f" [T0 {((t0_end - START_EQUITY) / START_EQUITY * 100):+.1f}% "
                         f"R={tst.range_r:+.1f} n={n} re={tst.range_entries}]")
                t0_total.wins += tst.wins
                t0_total.losses += tst.losses
                t0_total.range_r += tst.range_r
                t0_total.fees += tst.fees
                t0_end_sum += t0_end
                t0_n += 1
            except Exception as exc:
                line += f" [T0 FAILED {exc}]"
        print(line, flush=True)
    if not fast:
        print("TOTAL (avg end per symbol):")
        for cfg in CONFIGS:
            t = totals[cfg.name]
            n = t.wins + t.losses
            print(f"  {cfg.name}: avg_end={ends[cfg.name] / n_sym:.0f} "
                  f"R={t.trend_r + t.range_r:+.1f} "
                  f"(trend{t.trend_r:+.1f}/range{t.range_r:+.1f}) "
                  f"win={t.wins}/{n} fees={t.fees:.0f}")
        n = t0_total.wins + t0_total.losses
        print(f"  T0: avg_end={t0_end_sum / max(t0_n, 1):.0f} "
              f"R={t0_total.range_r:+.1f} win={t0_total.wins}/{n} "
              f"fees={t0_total.fees:.0f} (n_sym={t0_n})")
    print("BUY-AND-HOLD benchmark (same window, spot, no fees):")
    bhs = []
    for sym, raw in data.items():
        first, last = float(raw[0][4]), float(raw[-1][4])
        bh = (last - first) / first * 100
        bhs.append(bh)
        print(f"  {sym}: {first:.4f} -> {last:.4f} ({bh:+.1f}%)")
    print(f"  avg B&H: {sum(bhs) / len(bhs):+.1f}%")

    # ---- daily timeframe: K transferred bar-for-bar + momentum gate ----
    if fast:
        print("(4h matrix, T0 and daily skipped in BT_FAST mode)")
    else:
        print("DAILY (breakout + adds + halfTP, mom gate +/-20% over 90d):")
        d_tot = {"M_1d": Stats(), "N_1d": Stats()}
        d_end = {"M_1d": 0.0, "N_1d": 0.0}
        d_n = 0
        for sym in SYMBOLS:
            try:
                raw1d = fetch_klines(sym, "1d", None, LIMIT)
            except Exception as exc:
                print(f"  {sym}: 1D FETCH FAILED {exc}")
                continue
            if len(raw1d) < 160:
                print(f"  {sym}: only {len(raw1d)} daily bars, skipped")
                continue
            d_n += 1
            line = f"  {sym}({len(raw1d)}d):"
            for name, gate in (("M_1d", True), ("N_1d", False)):
                cfg = Cfg(name, False, True, True, False, mom_gate=gate)
                end, st = backtest_1d(raw1d, cfg)
                nn = st.wins + st.losses
                tot = st.trend_r
                line += (f" [{name} {((end - START_EQUITY) / START_EQUITY * 100):+.1f}% "
                         f"R={tot:+.1f} n={nn} te={st.trend_entries}+{st.adds}]")
                t = d_tot[name]
                t.wins += st.wins
                t.losses += st.losses
                t.trend_r += st.trend_r
                t.fees += st.fees
                d_end[name] += end
            print(line, flush=True)
            time.sleep(0.3)
        for name in ("M_1d", "N_1d"):
            t = d_tot[name]
            nn = t.wins + t.losses
            print(f"  {name}: avg_end={d_end[name] / max(d_n, 1):.0f} "
                  f"R={t.trend_r:+.1f} win={t.wins}/{nn} fees={t.fees:.0f} "
                  f"(n_sym={d_n})")

    # ---- classic grid: 10 arithmetic levels across the 50d Donchian box ----
    # Fixed USDT per level (fully invested at the bottom), FIFO lots, fills
    # on 4h closes crossing a level (intrabar crossings ignored: understates
    # BOTH profit and fees, roughly wash). Box exit (+/-2% buffer) liquidates
    # everything: grids die on trends, this prices that death in.
    print("GRID (10-level arithmetic, 50d box, 4900 USDT each):")
    for sym in ("BTCUSDT", "BNBUSDT", "ENAUSDT"):
        raw = data.get(sym)
        if not raw or len(raw) < 200:
            print(f"  {sym}: no data")
            continue
        closes = [float(r[4]) for r in raw]
        bh = max(closes[-250:-1])
        bl = min(closes[-250:-1])
        if bh <= bl:
            continue
        lv = [bl + (bh - bl) * k / 10 for k in range(11)]
        per_level_usdt = START_EQUITY / 10
        usdt = START_EQUITY
        lots: list[list[float]] = []  # [buy_level_idx, qty, buy_price]
        fees = 0.0
        trips = 0
        dead = False
        for c_prev, c in zip(closes[-250:-1], closes[-249:]):
            if c < bl * 0.98 or c > bh * 1.02:
                dead = True
                break
            if c == c_prev:
                continue
            direction = 1 if c > c_prev else -1
            rng = range(11) if direction > 0 else range(10, -1, -1)
            for k in rng:
                crossed = (c_prev < lv[k] <= c) if direction > 0 \
                    else (c_prev > lv[k] >= c)
                if not crossed:
                    continue
                if direction < 0:
                    qty = per_level_usdt / lv[k]
                    fee = per_level_usdt * FEE_RATE
                    if usdt < per_level_usdt + fee:
                        continue
                    usdt -= per_level_usdt + fee
                    fees += fee
                    lots.append([float(k), qty, lv[k]])
                else:
                    avail = sum(q for (kk, q, _) in lots if kk <= k)
                    sell = min(per_level_usdt / lv[k], avail)
                    if sell <= 0:
                        continue
                    need = sell
                    proceeds = 0.0
                    rest: list[list[float]] = []
                    for (kk, q, px) in lots:
                        if need > 0 and kk <= k and q > 0:
                            take = min(q, need)
                            need -= take
                            proceeds += take * lv[k]
                            trips += take / (per_level_usdt / lv[k])
                            if q - take > 1e-12:
                                rest.append([kk, q - take, px])
                        else:
                            rest.append([kk, q, px])
                    lots = rest
                    fee = proceeds * FEE_RATE
                    usdt += proceeds - fee
                    fees += fee
        inv = sum(q for (_, q, _) in lots)
        inv_px = closes[-1]
        if dead:
            usdt += inv * inv_px * (1 - FEE_RATE)
            fees += inv * inv_px * FEE_RATE
            inv = 0.0
        total = usdt + inv * inv_px
        print(f"  {sym}: box {bl:.4f}-{bh:.4f} "
              f"{((total - START_EQUITY) / START_EQUITY * 100):+.1f}% "
              f"(end={total:.0f}) trips={trips:.0f} fees={fees:.0f} "
              f"dead_on_break={'yes' if dead else 'no'} "
              f"leftover_inv={inv:.4f}")

    # ---- funding carry: delta-neutral short, 1yr of fundingRate history ----
    # Assumptions (stated): perfect hedge (spot P&L cancels short price P&L,
    # no basis drift), 1x short, fixed 2450 USDT notional per side on 4900
    # capital. ALWAYS = short always on. SELECTIVE = short on when the rate
    # is deeply negative (< -0.04%/period), off when it normalizes (>= 0),
    # i.e. WITH hysteresis: a single threshold churns in/out around the
    # line and dies on flip costs (measured: 324 flips on ATOM without it).
    # Each flip costs open+close (2 x 0.05%).
    print("FUNDING (delta-neutral short, 1yr, 2450 notional on 4900):")
    import time as _t2
    f_end = int(_t2.time() * 1000)
    f_start = f_end - 365 * 24 * 3600 * 1000
    NOTIONAL = START_EQUITY / 2
    FLIP_COST = 2 * NOTIONAL * FEE_RATE
    f_tot = {"always": 0.0, "sel": 0.0}
    for sym in SYMBOLS:
        recs: list[list] = []
        cursor: int | None = f_start
        try:
            while True:
                url = (f"https://fapi.binance.com/fapi/v1/fundingRate"
                       f"?symbol={sym}&limit=1000")
                if cursor is not None:
                    url += f"&startTime={cursor}"
                req = urllib.request.Request(
                    url, headers={"User-Agent": "sirius-backtest/2"})
                for attempt in range(3):
                    try:
                        with urllib.request.urlopen(req, timeout=30) as resp:
                            page = json.loads(resp.read().decode())
                        break
                    except Exception:
                        if attempt == 2:
                            raise
                        time.sleep(1.0 + attempt)
                if not page:
                    break
                fresh = [r for r in page
                         if int(r["fundingTime"]) > (recs[-1][0] if recs else 0)]
                if not fresh:
                    break
                recs.extend([(int(r["fundingTime"]), float(r["fundingRate"]))
                             for r in fresh])
                if len(page) < 1000 or recs[-1][0] >= f_end:
                    break
                cursor = recs[-1][0] + 1
                time.sleep(0.2)
        except Exception as exc:
            print(f"  {sym}: FUNDING FETCH FAILED {exc}")
            continue
        got = sum(-rate * NOTIONAL for (_, rate) in recs)
        sel = 0.0
        flips = 0
        on = False
        for (_, rate) in recs:
            if not on and rate < -0.0004:
                on = True
                flips += 1
            elif on and rate >= 0.0:
                on = False
                flips += 1
            if on:
                sel += -rate * NOTIONAL
        sel -= flips * FLIP_COST
        f_tot["always"] += got
        f_tot["sel"] += sel
        print(f"  {sym}: periods={len(recs)} "
              f"always={got:+.0f} ({got / START_EQUITY * 100:+.1f}%) "
              f"sel={sel:+.0f} ({sel / START_EQUITY * 100:+.1f}%) "
              f"flips={flips}")
        time.sleep(0.2)
    print(f"  FUNDING TOTAL on 4900 capital: "
          f"always={f_tot['always']:+.0f} "
          f"({f_tot['always'] / START_EQUITY * 100:+.1f}%/yr) "
          f"sel={f_tot['sel']:+.0f} "
          f"({f_tot['sel'] / START_EQUITY * 100:+.1f}%/yr)")

    # ---- Tony-spec: BTC daily, EMA21, breakout+pullback, pyramid,
    #      no fixed TP (trail only), 1% risk ----
    print("TONY (BTC daily, EMA21, 1% risk, no fixed TP):")
    try:
        btc = fetch_klines("BTCUSDT", "1d", None, LIMIT)
    except Exception as exc:
        print(f"  BTC 1D FETCH FAILED {exc}")
        btc = []
    if len(btc) >= 300:
        for name, mode, sq in (("TY_ATR", "atr", False),
                               ("TY_WIDE", "wide", False),
                               ("TY_SQ", "wide", True)):
            end, st, st_l, st_s = backtest_tony(btc, mode, sq)
            nn = st.wins + st.losses
            nl = st_l.wins + st_l.losses
            ns = st_s.wins + st_s.losses
            print(f"  {name}({len(btc)}d): "
                  f"{((end - START_EQUITY) / START_EQUITY * 100):+.1f}% "
                  f"R={st.trend_r:+.1f} n={nn} te={st.trend_entries}+{st.adds} "
                  f"[long R={st_l.trend_r:+.1f}/{nl} "
                  f"short R={st_s.trend_r:+.1f}/{ns}] fees={st.fees:.0f}",
                  flush=True)
        first, last = float(btc[0][4]), float(btc[-1][4])
        print(f"  BTC B&H: {first:.0f} -> {last:.0f} "
              f"({(last - first) / first * 100:+.1f}%)")

        # ---- spot timing (unplayed field): hold BTC spot only when
        # close > SMA200, else cash. No leverage, no short, ~12 trades/yr.
        # Answers whether SLOW quant works where fast quant died.
        closes = [float(r[4]) for r in btc]
        sma = []
        window = 200
        for i in range(len(closes)):
            seg = closes[max(0, i - window + 1):i + 1]
            sma.append(sum(seg) / len(seg))
        eq = START_EQUITY
        coins = 0.0
        peak = START_EQUITY
        max_dd = 0.0
        bh_peak = START_EQUITY
        bh_dd = 0.0
        bh_eq = START_EQUITY
        n_trades = 0
        start_i = 210
        bh_entry = closes[start_i]
        for i in range(start_i, len(closes)):
            px = closes[i]
            bh_eq = START_EQUITY * px / bh_entry
            bh_peak = max(bh_peak, bh_eq)
            bh_dd = min(bh_dd, (bh_eq - bh_peak) / bh_peak * 100)
            if px > sma[i] and coins == 0:
                coins = eq / px
                eq = 0.0
                n_trades += 1
            elif px <= sma[i] and coins > 0:
                eq = coins * px
                coins = 0.0
                n_trades += 1
            tot = eq + coins * px
            peak = max(peak, tot)
            max_dd = min(max_dd, (tot - peak) / peak * 100)
        tot = eq + coins * closes[-1]
        print(f"  SMA200 timing: {((tot - START_EQUITY) / START_EQUITY * 100):+.1f}% "
              f"(end={tot:.0f}) maxDD={max_dd:.1f}% trades={n_trades} "
              f"vs B&H {((bh_eq - START_EQUITY) / START_EQUITY * 100):+.1f}% "
              f"maxDD={bh_dd:.1f}%")

    # ---- 15m standalone: K transferred bar-for-bar, 90d window ----
    # Answers whether 15m carries its own edge. Prior: no — frequency
    # multiplies fees while edge stays zero (1d ~= 0 > 4h ~= -2%).
    print("15M (K breakout skeleton, 90d window):")
    import time as _time
    since_90d = int(_time.time() * 1000) - 90 * 24 * 3600 * 1000
    m15_tot = Stats()
    m15_end = 0.0
    m15_n = 0
    k_cfg = Cfg("K_break", False, True, True, False,
                False, False, True, False)
    for sym in SYMBOLS:
        bars15: list[list] = []
        cursor: int | None = since_90d
        try:
            while True:
                page = fetch_klines(sym, "15m", cursor, 1000)
                if not page:
                    break
                if bars15 and page[0][0] <= bars15[-1][0]:
                    page = [r for r in page if r[0] > bars15[-1][0]]
                    if not page:
                        break
                bars15.extend(page)
                if len(page) < 1000:
                    break
                cursor = page[-1][6] + 1
                time.sleep(0.2)
        except Exception as exc:
            print(f"  {sym}: 15M FETCH FAILED {exc}")
            continue
        if len(bars15) < 500:
            print(f"  {sym}: only {len(bars15)} 15m bars, skipped")
            continue
        m15_n += 1
        end, st = backtest(bars15, k_cfg)
        nn = st.wins + st.losses
        tot = st.trend_r + st.range_r
        print(f"  {sym}({len(bars15)}b): "
              f"{((end - START_EQUITY) / START_EQUITY * 100):+.1f}% "
              f"R={tot:+.1f} n={nn} te={st.trend_entries}+{st.adds}",
              flush=True)
        m15_tot.wins += st.wins
        m15_tot.losses += st.losses
        m15_tot.trend_r += st.trend_r
        m15_tot.range_r += st.range_r
        m15_tot.fees += st.fees
        m15_end += end
        time.sleep(0.2)
    nn = m15_tot.wins + m15_tot.losses
    print(f"  15M TOTAL: avg_end={m15_end / max(m15_n, 1):.0f} "
          f"R={m15_tot.trend_r + m15_tot.range_r:+.1f} "
          f"win={m15_tot.wins}/{nn} fees={m15_tot.fees:.0f} "
          f"(n_sym={m15_n})")


if __name__ == "__main__":
    main()
