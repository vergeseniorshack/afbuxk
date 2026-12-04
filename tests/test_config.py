# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for core.config (env parsing, validation, desensitization)."""

from __future__ import annotations

import os

import pytest

from sirius.core.config import DEFAULT_KLINE_TTL_S, Settings

_MANAGED_PREFIXES = ("MYSQL_", "BINANCE_", "OPENAI_", "SIRIUS_")


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith(_MANAGED_PREFIXES):
            monkeypatch.delenv(name, raising=False)


def _valid_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("MYSQL_URL", "mysql://u:pw@127.0.0.1:3306/sirius")
    monkeypatch.setenv("BINANCE_API_KEY", "k")
    monkeypatch.setenv("BINANCE_API_SECRET", "s")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("BINANCE_SYNC_SYMBOLS", "ALL")


def test_from_env_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    settings = Settings.from_env()
    assert settings.sync.symbols == ("ALL",)
    assert settings.sync.start_time_ms is None
    assert settings.schedule.scan_interval_s == 600.0
    assert settings.kline_ttl_s == DEFAULT_KLINE_TTL_S
    assert settings.daily_budget_usd == 2.0
    assert settings.llm_providers[0].timeout_s == 120.0


def test_missing_required_names_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Settings.from_env()


def test_missing_sync_symbols_defaults_to_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _valid_env(monkeypatch)
    monkeypatch.delenv("BINANCE_SYNC_SYMBOLS")
    assert Settings.from_env().sync.symbols == ("ALL",)


def test_symbols_all_and_list(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    monkeypatch.setenv("BINANCE_SYNC_SYMBOLS", "btcusdt, ETHUSDT,btcusdt")
    settings = Settings.from_env()
    assert settings.sync.symbols == ("BTCUSDT", "ETHUSDT")


def test_start_time_millis_and_iso(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    monkeypatch.setenv("BINANCE_SYNC_START_TIME", "1725148800000")
    assert Settings.from_env().sync.start_time_ms == 1725148800000
    monkeypatch.setenv("BINANCE_SYNC_START_TIME", "2024-09-01T00:00:00Z")
    assert Settings.from_env().sync.start_time_ms == 1725148800000
    monkeypatch.setenv("BINANCE_SYNC_START_TIME", "2024-09-01")
    with pytest.raises(ValueError, match="BINANCE_SYNC_START_TIME"):
        Settings.from_env()


def test_kline_ttl_override_and_rejections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _valid_env(monkeypatch)
    monkeypatch.setenv("SIRIUS_KLINE_TTL_S", '{"1m": 30}')
    settings = Settings.from_env()
    assert settings.kline_ttl_s["1m"] == 30
    assert settings.kline_ttl_s["5m"] == DEFAULT_KLINE_TTL_S["5m"]
    for bad in ('{"9m": 10}', '{"1m": -1}', '{"1m": "x"}', "[1,2]", "{oops"):
        monkeypatch.setenv("SIRIUS_KLINE_TTL_S", bad)
        with pytest.raises(ValueError, match="SIRIUS_KLINE_TTL_S"):
            Settings.from_env()


def test_backup_provider_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    monkeypatch.setenv("OPENAI_BACKUP_1_API_KEY", "bk")
    monkeypatch.setenv("OPENAI_BACKUP_1_MODEL", "backup-model")
    settings = Settings.from_env()
    assert [p.name for p in settings.llm_providers] == ["primary", "backup_1"]
    assert settings.llm_providers[1].model == "backup-model"


def test_secrets_never_in_repr_or_describe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _valid_env(monkeypatch)
    settings = Settings.from_env()
    blob = repr(settings) + settings.describe()
    assert "sk-test" not in blob
    assert "mysql://u:pw@" not in blob
    assert "***" in settings.describe()


def test_job_enable_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    assert Settings.from_env().schedule.scan_enabled is True
    monkeypatch.setenv("SIRIUS_SCAN_ENABLED", "false")
    monkeypatch.setenv("SIRIUS_MANAGE_ENABLED", "0")
    schedule = Settings.from_env().schedule
    assert schedule.scan_enabled is False
    assert schedule.manage_enabled is False
    assert schedule.sync_enabled is True
    assert schedule.overview_enabled is True
    monkeypatch.setenv("SIRIUS_OVERVIEW_ENABLED", "false")
    assert Settings.from_env().schedule.overview_enabled is False
    monkeypatch.setenv("SIRIUS_SYNC_ENABLED", "nope")
    with pytest.raises(ValueError, match="SIRIUS_SYNC_ENABLED"):
        Settings.from_env()


def test_market_min_avg_trade_value(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    assert Settings.from_env().market.min_avg_trade_value_usd == 50.0
    assert Settings.from_env().market.tradfi_enabled is True
    monkeypatch.setenv("SIRIUS_MIN_AVG_TRADE_VALUE_USD", "0")
    assert Settings.from_env().market.min_avg_trade_value_usd == 0
    monkeypatch.setenv("SIRIUS_MIN_AVG_TRADE_VALUE_USD", "-1")
    with pytest.raises(ValueError, match="min_avg_trade_value"):
        Settings.from_env()
    monkeypatch.setenv("SIRIUS_MIN_AVG_TRADE_VALUE_USD", "lots")
    with pytest.raises(ValueError, match="SIRIUS_MIN_AVG_TRADE_VALUE_USD"):
        Settings.from_env()


def test_market_tradfi_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    assert Settings.from_env().market.tradfi_enabled is True
    monkeypatch.setenv("SIRIUS_TRADFI_ENABLED", "false")
    assert Settings.from_env().market.tradfi_enabled is False
    monkeypatch.setenv("SIRIUS_TRADFI_ENABLED", "0")
    assert Settings.from_env().market.tradfi_enabled is False
    monkeypatch.setenv("SIRIUS_TRADFI_ENABLED", "maybe")
    with pytest.raises(ValueError, match="SIRIUS_TRADFI_ENABLED"):
        Settings.from_env()


def test_llm_max_tokens_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_env(monkeypatch)
    assert Settings.from_env().llm_providers[0].max_tokens is None
    assert Settings.from_env().llm_providers[0].protocol == "chat"
    monkeypatch.setenv("OPENAI_MAX_TOKENS", "65535")
    monkeypatch.setenv("OPENAI_PROTOCOL", "responses")
    assert Settings.from_env().llm_providers[0].max_tokens == 65535
    assert Settings.from_env().llm_providers[0].protocol == "responses"
    monkeypatch.setenv("OPENAI_MAX_TOKENS", "0")
    with pytest.raises(ValueError, match="OPENAI_MAX_TOKENS"):
        Settings.from_env()
    monkeypatch.delenv("OPENAI_MAX_TOKENS")
    monkeypatch.setenv("OPENAI_PROTOCOL", "smoke")
    with pytest.raises(ValueError, match="OPENAI_PROTOCOL"):
        Settings.from_env()
