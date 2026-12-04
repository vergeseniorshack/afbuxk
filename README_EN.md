<div align="center">

# Sirius — LLM-Powered AI Trading Bot for Binance Futures

**AI Crypto Trading Bot for Binance USDⓈ-M Futures · LLM Agent · Trend Following · Automated Risk Control**

[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue?logo=python)](https://www.python.org/)
[![uv](https://img.shields.io/badge/uv-package_manager-black?logo=uv)](https://docs.astral.sh/uv/)
[![pytest](https://img.shields.io/badge/pytest-passing-green?logo=pytest)](tests/)
[![ruff](https://img.shields.io/badge/ruff-lint-orange?logo=ruff)](https://docs.astral.sh/ruff/)
[![mypy strict](https://img.shields.io/badge/mypy-strict-blue)](https://mypy-lang.org/)

*The LLM makes decisions. Code enforces risk. Let AI trade crypto — without letting it gamble.*

[Quickstart](#-quickstart) · [Features](#-features) · [Architecture](#%EF%B8%8F-architecture) · [Config](#%EF%B8%8F-key-config-env) · [Docs](#-docs) · [FAQ](#-faq)

[中文版](README.md)

</div>

> ⚠️ **Risk warning**: this is a live trading bot connected to real exchange APIs — every order spends real money. Validate thoroughly on testnet / small funds before going live. The authors are not responsible for any trading losses.

## ✨ Features

| Capability | Description |
|---|---|
| 🔍 **AI market scan** | Scheduled pool sweep across majors + TradFi stock perps; only LIMIT probe entries at R:R≥3, always armed with a whole-position STOP in the same run |
| 🛡️ **Protection sentinel** | Persistent WebSocket user-data stream; auto-arms a 2×ATR whole-position STOP after fills lacking one; refuses dust-ATR suicide STOPs |
| 📊 **Position/order management** | Trails protection, clears stale orders; skips quietly (no LLM cost) when flat |
| 🕰️ **TradFi session awareness** | US/KR/HK/CN cash-session tables plus exchange underlying mapping; off-hours, flat tape and halts are skipped automatically |
| 💰 **Fee optimization** | System-level maker preference (resting LIMIT orders); zero maker-fee TradFi promos fully exploited |
| 📒 **Truth sync + reconcile** | Orders/trades/funding synced every minute with FIFO ledger rebuild; exchange-vs-local mismatch pages immediately |
| 📲 **Feishu alerts** | Only WS execution confirmations (placed/filled/cancelled/closed) + account overview cards + safety alerts — routine scans stay silent |
| 🔒 **Fail-closed risk** | Leverage, margin mode and per-order caps are hard-enforced in code; the LLM cannot bypass them |

## 🏗️ Architecture

```
tools/      37 LLM-callable tools (read-only run parallel, writes serial) + hard risk caps
brain/      Bounded LLM/tool loop (max 64 steps, repeat-call guard, instant fail on quota errors)
sync/       Truth ledger: fetch → dedupe → FIFO → store
scheduler/  Generic interval scheduler (no overlap + per-tick watchdog timeout)
notify/     Feishu cards/text/account overview (decoupled from business logic)
infra/      Binance REST/WS, MySQL pool (read/write timeouts), token-bucket limiter
application/ Job orchestration + protection sentinel + reconcile + runtime wiring
```

Every word the LLM sees is generated from code and auditable: [`docs/PROMPTS.md`](docs/PROMPTS.md) (docs are in Chinese; edit English in source, Chinese in `scripts/dump_prompts.py`, then re-run the generator).

## 🚀 Quickstart

```bash
uv sync
cp .env.example .env   # fill in keys, see table below
uv run python -m sirius doctor   # 4-way self check: db / binance / llm / feishu
uv run sirius                    # start the main loop
```

Other entry points: `sirius-sync` (manual truth replay), `sirius-feishu-setup` (Feishu binding QR code).

## ⚙️ Key config (`.env`)

| Variable | Description |
|---|---|
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | Futures API (futures-only permission recommended, withdrawals off, IP-bound) |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL` | OpenAI-compatible LLM |
| `SIRIUS_MIN_AVG_TRADE_VALUE_USD` | Pool liquidity floor, default 50 |
| `SIRIUS_TRADFI_ENABLED` | TradFi lane master switch, default true |
| `SIRIUS_SCAN_INTERVAL_SECONDS` etc. | Per-job intervals, see [`.env.example`](.env.example) |

## 📚 Docs (in Chinese)

- [`docs/PRD.md`](docs/PRD.md) — product requirements
- [`docs/FUNCTIONAL_MAP.md`](docs/FUNCTIONAL_MAP.md) — canonical feature map
- [`docs/DEV_PLAN.md`](docs/DEV_PLAN.md) — dev plan
- [`docs/PROMPTS.md`](docs/PROMPTS.md) — LLM prompt overview (generated from code)

## ❓ FAQ

**Q: What is the strategy?**
A: Trend following + probe-and-pyramid: trend only, never chop; first entry is a probe, adds only on floating profit, never averages losers; every trade needs R:R≥3 with the stop beyond real support/resistance (~1.5–2× ATR); no fixed take-profit — STOPs move to breakeven then trail. See the money doctrine in `docs/PROMPTS.md`.

**Q: Can the LLM place rogue orders?**
A: No. The LLM can only call tools, and every hard constraint (leverage cap, margin mode, per-order notional cap, STOP-required opens) is fail-closed enforced in the tool layer — violations are rejected with structured errors.

**Q: Which markets?**
A: Binance USDT-margined perpetuals (majors + TradFi stock/index perps with session awareness and a kill switch).

**Q: How much capital to start?**
A: Each trade risks only a small fraction of equity (tunable in risk config). Run at least a month on testnet or small funds with zero reconcile diffs before sizing up.

**Q: Are Feishu alerts noisy?**
A: No. Routine scans/management only log; you get execution confirmations, the account overview, and safety alerts.

## 🛠️ Development

```bash
uv run pytest -q        # full test suite
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy src/sirius  # strict
uv run python scripts/dump_prompts.py   # re-run after prompt changes
```

---

*Keywords: AI trading bot, crypto trading bot, Binance futures bot, LLM agent, quantitative trading, algorithmic trading, perpetual futures, TradFi, Feishu notifications*


---

📡 free trading signals — daily picks → [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
