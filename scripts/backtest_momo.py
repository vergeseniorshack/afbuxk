# free signals: https://194-242-56-10.sslip.io/m/gh
"""Concentrated momentum + pyramid (the monster-capture machine).

DIFFERS from backtest_trend.py equal-weight tests: every month pick the
TOP 3 coins by 90d momentum from the liquid USDT-perp pool, concentrate,
pyramid winners. Long only.

Frozen spec (no tuning after seeing results):
  Universe: top 150 USDT perps by 24h quoteVolume, 90d+ history required.
  Rebalance: every 30d. Rank eligible by 90d momentum, take top 3 with
    mom > +20%, else hold cash. Max 3 concurrent positions.
  Keep rule: at rebalance, keep winners still ranked top 10 with mom > 0;
    close the rest at close. Fill empty slots with new picks only.
  Entry: 2% of lottery equity risk, stop 2.5*ATR14(daily).
  Pyramid: blended floating >= +1R and all stops at breakeven, >= 3d
    apart, max 2 adds (same 2% risk unit).
  Exits: breakeven at +1R, NO fixed TP, trail = peak * 0.8 (Tony 20%).
  Costs: 0.05% taker per side, all fees inside R and equity (R===equity).
Known bias (stated): top150 by TODAY's volume = survivorship bias; dead
coins are missing, which flatters long momentum. Direction of bias: up.

Usage: .venv/bin/python scripts/backtest_momo.py
Public endpoints only, no keys, writes nothing to the DB.
"""

from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass, field

UA = {"User-Agent": "sirius-momo/1"}
START_EQUITY = 4900.0
RISK_PCT = 0.02
STOP_ATR = 2.5
MAX_ADDS = 2
MIN_DAYS_BETWEEN_ADDS = 3
FEE_RATE = 0.0005
MOM_BARS = 90
MOM_MIN = 0.20
TOP_N = 3
KEEP_RANK = 10
REBAL_DAYS = 30
BOX_BARS = 50
MIN_HISTORY = 120


def get(url: str, retries: int = 3):
    last = None
    for a in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = e
            time.sleep(1 + a)
    raise RuntimeError(f"GET failed {url}: {last}")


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


@dataclass
class Unit:
    sym: str
    entry: float
    qty: float
    stop: float
    risk_usd: float
    entry_day: int
    peak: float = 0.0
    be_done: bool = False
    open_fee: float = 0.0


@dataclass
class Stats:
    wins: int = 0
    losses: int = 0
    r: float = 0.0
    fees: float = 0.0
    entries: int = 0
    adds: int = 0
    monsters: int = 0  # closes with R >= +5


def main() -> None:
    tickers = get("https://fapi.binance.com/fapi/v1/ticker/24hr")
    usdt = sorted(
        (t for t in tickers if t["symbol"].endswith("USDT")),
        key=lambda t: float(t["quoteVolume"]), reverse=True)[:150]
    syms = [t["symbol"] for t in usdt]
    print(f"pool: {len(syms)} symbols", flush=True)

    data: dict[str, dict] = {}
    for s in syms:
        try:
            kl = get(f"https://fapi.binance.com/fapi/v1/klines?symbol={s}"
                     f"&interval=1d&limit=1500")
            if len(kl) < MIN_HISTORY + 5:
                continue
            closes = [float(r[4]) for r in kl]
            data[s] = {
                "ts": [int(r[0]) for r in kl],
                "o": [float(r[1]) for r in kl],
                "h": [float(r[2]) for r in kl],
                "l": [float(r[3]) for r in kl],
                "c": closes,
                "atr": atr([float(r[2]) for r in kl],
                           [float(r[3]) for r in kl], closes),
            }
        except Exception as e:
            print(f"  {s}: FETCH FAILED {e}")
        time.sleep(0.15)
    print(f"with history: {len(data)}", flush=True)

    # master grid = BTC timestamps (longest history)
    master = max(data.values(), key=lambda d: len(d["ts"]))["ts"]
    idx: dict[str, dict[int, int]] = {}
    for s, d in data.items():
        idx[s] = {t: i for i, t in enumerate(d["ts"])}

    equity = START_EQUITY
    units: list[Unit] = []
    st = Stats()
    adds_open: dict[str, int] = {}
    last_add: dict[str, int] = {}
    peak = START_EQUITY
    max_dd = 0.0
    monsters_log: list[str] = []

    def mom(s: str, mi: int) -> float | None:
        i = idx[s].get(master[mi])
        if i is None or i < MOM_BARS:
            return None
        base = data[s]["c"][i - MOM_BARS]
        return data[s]["c"][i] / base - 1 if base > 0 else None

    def close(u: Unit, price: float) -> None:
        nonlocal equity
        pnl = (price - u.entry) * u.qty
        fee = price * u.qty * FEE_RATE + u.open_fee
        equity += pnl - fee
        st.fees += fee
        r = (pnl - fee) / u.risk_usd if u.risk_usd > 0 else 0.0
        st.r += r
        if r >= 0:
            st.wins += 1
        else:
            st.losses += 1
        if r >= 5:
            st.monsters += 1
            monsters_log.append(f"{u.sym} {r:+.1f}R")
        u.qty = 0.0

    start_mi = 0
    # need 120d history on enough coins: find first day with >= 20 eligible
    for mi in range(len(master)):
        n_elig = sum(1 for s in data
                     if idx[s].get(master[mi], -1) >= MIN_HISTORY)
        if n_elig >= 20:
            start_mi = mi
            break

    for mi in range(start_mi, len(master)):
        # manage open units on each coin's own bar for this date
        for u in list(units):
            d = data[u.sym]
            i = idx[u.sym].get(master[mi])
            if i is None or i <= u.entry_day:
                continue
            floating = (d["c"][i] - u.entry) * u.qty
            u.peak = max(u.peak or u.entry, d["h"][i])
            if not u.be_done and floating >= u.risk_usd:
                u.stop = max(u.stop, u.entry)
                u.be_done = True
            if floating >= 2 * u.risk_usd:
                u.stop = max(u.stop, u.peak * 0.8)
            if d["l"][i] <= u.stop:
                fill = min(u.stop, d["o"][i])
                close(u, fill)
                units.remove(u)
                continue
        # pyramid adds (symbol level, blended floating >= +1R)
        by_sym: dict[str, list[Unit]] = {}
        for u in units:
            by_sym.setdefault(u.sym, []).append(u)
        for s, us in by_sym.items():
            d = data[s]
            i = idx[s].get(master[mi])
            if i is None:
                continue
            if (adds_open.get(s, 0) < MAX_ADDS
                    and all(u.be_done for u in us)
                    and i - last_add.get(s, -99) >= MIN_DAYS_BETWEEN_ADDS
                    and sum((d["c"][i] - u.entry) * u.qty for u in us)
                    >= sum(u.risk_usd for u in us)):
                risk_usd = equity * RISK_PCT
                sd = STOP_ATR * d["atr"][i]
                if sd > 0:
                    qty = risk_usd / sd
                    fee = d["c"][i] * qty * FEE_RATE
                    equity -= fee
                    st.fees += fee
                    units.append(Unit(s, d["c"][i], qty, d["c"][i] - sd,
                                      risk_usd, i, peak=d["c"][i],
                                      open_fee=fee))
                    st.adds += 1
                    adds_open[s] = adds_open.get(s, 0) + 1
                    last_add[s] = i
        # monthly rebalance
        if (mi - start_mi) % REBAL_DAYS == 0:
            ranked = []
            for s in data:
                m = mom(s, mi)
                if m is not None and idx[s].get(master[mi], -1) >= MIN_HISTORY:
                    ranked.append((m, s))
            ranked.sort(reverse=True)
            rank_of = {s: r for r, (_, s) in enumerate(ranked)}
            for u in list(units):
                rk = rank_of.get(u.sym, 10**9)
                m = mom(u.sym, mi)
                if rk > KEEP_RANK or (m is not None and m <= 0):
                    d = data[u.sym]
                    i = idx[u.sym].get(master[mi])
                    if i is not None and i > u.entry_day:
                        close(u, d["c"][i])
                    else:
                        # stale bars (dead coin): exit at last known close
                        # with full accounting instead of vanishing it.
                        close(u, d["c"][-1])
                    units.remove(u)
            held = {u.sym for u in units}
            for (m, s) in ranked:
                if len(held) >= TOP_N:
                    break
                if m <= MOM_MIN or s in held:
                    continue
                d = data[s]
                i = idx[s][master[mi]]
                risk_usd = equity * RISK_PCT
                sd = STOP_ATR * d["atr"][i]
                if sd <= 0:
                    continue
                qty = risk_usd / sd
                fee = d["c"][i] * qty * FEE_RATE
                equity -= fee
                st.fees += fee
                units.append(Unit(s, d["c"][i], qty, d["c"][i] - sd,
                                  risk_usd, i, peak=d["c"][i],
                                  open_fee=fee))
                held.add(s)
                st.entries += 1
                adds_open[s] = 0
                last_add[s] = i
        tot = equity + sum((data[u.sym]["c"][idx[u.sym][master[mi]]] - u.entry)
                           * u.qty for u in units
                           if master[mi] in idx[u.sym])
        peak = max(peak, tot)
        max_dd = min(max_dd, (tot - peak) / peak * 100)

    mtm = 0.0
    for u in units:
        d = data[u.sym]
        mtm += (d["c"][-1] - u.entry) * u.qty
    tot = equity + mtm
    n = st.wins + st.losses
    print(f"MOMO: {((tot - START_EQUITY) / START_EQUITY * 100):+.1f}% "
          f"(end={tot:.0f}) R={st.r:+.1f} n={n} "
          f"entries={st.entries}+{st.adds} monsters(>=5R)={st.monsters} "
          f"maxDD={max_dd:.1f}% fees={st.fees:.0f}")
    print("monster captures:", "; ".join(monsters_log[:20]) or "none")




if __name__ == "__main__":
    main()
