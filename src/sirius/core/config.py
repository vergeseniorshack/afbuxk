# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Centralized environment configuration.

All runtime settings are frozen value objects built by ``Settings.from_env()``.
Missing required variables fail fast with the variable name in the message.
Secrets never appear in ``repr``/``describe()`` output.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from sirius.core.risk import RiskConfig

DEFAULT_KLINE_TTL_S: dict[str, int] = {
    "1m": 15,
    "3m": 60,
    "5m": 60,
    "15m": 180,
    "30m": 180,
    "1h": 600,
    "2h": 600,
    "4h": 1800,
    "6h": 1800,
    "8h": 1800,
    "12h": 1800,
    "1d": 3600,
    "3d": 3600,
    "1w": 3600,
    "1M": 3600,
}

KLINE_INTERVALS = frozenset(DEFAULT_KLINE_TTL_S)


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def _optional_env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        result = float(value.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if result <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return result


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _parse_start_time_ms(raw: str) -> int:
    text = raw.strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            "BINANCE_SYNC_START_TIME must be UTC ISO-8601 or millis int"
        ) from exc
    if parsed.tzinfo is None:
        raise ValueError("BINANCE_SYNC_START_TIME must include a UTC timezone")
    return int(parsed.timestamp() * 1000)


def _parse_kline_ttl(raw: str | None) -> dict[str, int]:
    merged = dict(DEFAULT_KLINE_TTL_S)
    if raw is None or not raw.strip():
        return merged
    try:
        overrides = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("SIRIUS_KLINE_TTL_S must be a JSON object") from exc
    if not isinstance(overrides, dict):
        raise ValueError("SIRIUS_KLINE_TTL_S must be a JSON object")
    for key, value in overrides.items():
        if key not in KLINE_INTERVALS:
            raise ValueError(f"SIRIUS_KLINE_TTL_S has unknown interval: {key!r}")
        if type(value) is not int or value <= 0:
            raise ValueError(f"SIRIUS_KLINE_TTL_S[{key}] must be a positive integer")
        merged[key] = value
    return merged


def _parse_symbols(raw: str | None) -> tuple[str, ...]:
    # Sync always covers the whole account; an explicit list is only an
    # escape hatch. Missing/empty means ALL.
    if raw is None or not raw.strip() or raw.strip().upper() == "ALL":
        return ("ALL",)
    symbols: list[str] = []
    for item in raw.split(","):
        symbol = item.strip().upper()
        if symbol and symbol not in symbols:
            symbols.append(symbol)
    if not symbols:
        raise ValueError("BINANCE_SYNC_SYMBOLS must contain at least one symbol")
    return tuple(symbols)


def _masked_mysql_url(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port else ""
        db = parts.path.strip("/")
        user = parts.username or "?"
        return f"{parts.scheme}://{user}:***@{host}{port}/{db}"
    except Exception:
        return "mysql://***"


@dataclass(frozen=True, slots=True)
class BinanceConfig:
    """Binance connection settings (secrets excluded from repr)."""

    api_key: str = field(repr=False)
    api_secret: str = field(repr=False)
    rest_base_url: str = "https://fapi.binance.com"
    ws_stream_url: str = "wss://fstream.binance.com"
    request_timeout_ms: int = 10_000
    signed_request_delay_ms: int = 200
    signed_recv_window_ms: int = 60_000
    reconnect_delay_ms: int = 1_000
    reconnect_attempts: int = 3

    def __post_init__(self) -> None:
        if not self.api_key.strip():
            raise ValueError("BINANCE_API_KEY is required")
        if not self.api_secret.strip():
            raise ValueError("BINANCE_API_SECRET is required")
        if self.request_timeout_ms <= 0:
            raise ValueError("BINANCE_REQUEST_TIMEOUT_MS must be greater than zero")
        if self.signed_request_delay_ms < 0:
            raise ValueError("BINANCE_SIGNED_REQUEST_DELAY_MS cannot be negative")
        if not 1 <= self.signed_recv_window_ms <= 60_000:
            raise ValueError("BINANCE_RECV_WINDOW_MS must be between 1 and 60000")
        if self.reconnect_delay_ms < 0:
            raise ValueError("BINANCE_RECONNECT_DELAY_MS cannot be negative")
        if self.reconnect_attempts < 0:
            raise ValueError("BINANCE_RECONNECT_ATTEMPTS cannot be negative")

    @classmethod
    def from_env(cls) -> BinanceConfig:
        return cls(
            api_key=_required_env("BINANCE_API_KEY"),
            api_secret=_required_env("BINANCE_API_SECRET"),
            rest_base_url=_optional_env(
                "BINANCE_FUTURES_REST_URL", "https://fapi.binance.com"
            ).rstrip("/"),
            ws_stream_url=_optional_env(
                "BINANCE_FUTURES_WS_URL", "wss://fstream.binance.com"
            ).rstrip("/"),
            request_timeout_ms=_int_env("BINANCE_REQUEST_TIMEOUT_MS", 10_000),
            signed_request_delay_ms=_int_env("BINANCE_SIGNED_REQUEST_DELAY_MS", 200),
            signed_recv_window_ms=_int_env("BINANCE_RECV_WINDOW_MS", 60_000),
            reconnect_delay_ms=_int_env("BINANCE_RECONNECT_DELAY_MS", 1_000),
            reconnect_attempts=_int_env("BINANCE_RECONNECT_ATTEMPTS", 3),
        )


@dataclass(frozen=True, slots=True)
class LlmProviderConfig:
    """One OpenAI-compatible provider (key excluded from repr)."""

    name: str
    model: str
    api_key: str = field(repr=False)
    base_url: str | None = None
    temperature: float = 0.2
    timeout_s: float = 120.0
    max_tokens: int | None = None
    protocol: str = "chat"

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("provider name is required")
        if not self.model.strip():
            raise ValueError("provider model is required")
        if not self.api_key.strip():
            raise ValueError(f"{self.name} api_key is required")
        if not 0 <= self.temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be greater than zero")
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValueError("max_tokens must be greater than zero")
        if self.protocol not in ("chat", "responses"):
            raise ValueError("protocol must be chat or responses")


@dataclass(frozen=True, slots=True)
class SyncConfig:
    """Truth-table sync scope and checkpoint behavior."""

    symbols: tuple[str, ...]
    start_time_ms: int | None = None
    overlap_ms: int = 600_000
    page_limit: int = 1000

    def __post_init__(self) -> None:
        if not self.symbols:
            raise ValueError("BINANCE_SYNC_SYMBOLS must contain at least one symbol")
        if self.overlap_ms < 0:
            raise ValueError("BINANCE_SYNC_OVERLAP_MS cannot be negative")
        if not 1 <= self.page_limit <= 1000:
            raise ValueError("BINANCE_SYNC_PAGE_LIMIT must be between 1 and 1000")

    @classmethod
    def from_env(cls) -> SyncConfig:
        raw_start = os.getenv("BINANCE_SYNC_START_TIME")
        return cls(
            symbols=_parse_symbols(os.getenv("BINANCE_SYNC_SYMBOLS")),
            start_time_ms=(
                _parse_start_time_ms(raw_start)
                if raw_start and raw_start.strip()
                else None
            ),
            overlap_ms=_int_env("BINANCE_SYNC_OVERLAP_MS", 600_000),
            page_limit=_int_env("BINANCE_SYNC_PAGE_LIMIT", 1000),
        )


@dataclass(frozen=True, slots=True)
class MarketConfig:
    """Market pool filters (LLM cannot override these)."""

    min_avg_trade_value_usd: float = 50.0
    tradfi_enabled: bool = True

    def __post_init__(self) -> None:
        value = self.min_avg_trade_value_usd
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("min_avg_trade_value_usd must be a number")
        if value < 0:
            raise ValueError("min_avg_trade_value_usd cannot be negative")
        if not isinstance(self.tradfi_enabled, bool):
            raise ValueError("tradfi_enabled must be a boolean")

    @classmethod
    def from_env(cls) -> MarketConfig:
        raw = os.getenv("SIRIUS_MIN_AVG_TRADE_VALUE_USD")
        if raw is None or not raw.strip():
            return cls(tradfi_enabled=_bool_env("SIRIUS_TRADFI_ENABLED", True))
        try:
            value = float(raw.strip())
        except ValueError as exc:
            raise ValueError("SIRIUS_MIN_AVG_TRADE_VALUE_USD must be a number") from exc
        return cls(
            min_avg_trade_value_usd=value,
            tradfi_enabled=_bool_env("SIRIUS_TRADFI_ENABLED", True),
        )


@dataclass(frozen=True, slots=True)
class ScheduleConfig:
    """Job intervals and Brain limits."""

    scan_interval_s: float = 600.0
    manage_interval_s: float = 600.0
    sync_interval_s: float = 60.0
    brain_max_steps: int = 64
    scan_enabled: bool = True
    manage_enabled: bool = True
    sync_enabled: bool = True
    reconcile_enabled: bool = True
    overview_enabled: bool = True
    protection_enabled: bool = True

    def __post_init__(self) -> None:
        for name in (
            "scan_interval_s",
            "manage_interval_s",
            "sync_interval_s",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be greater than zero")
        if self.brain_max_steps <= 0:
            raise ValueError("brain_max_steps must be greater than zero")

    @classmethod
    def from_env(cls) -> ScheduleConfig:
        return cls(
            scan_interval_s=_float_env("SIRIUS_SCAN_INTERVAL_SECONDS", 600.0),
            manage_interval_s=_float_env("SIRIUS_MANAGE_INTERVAL_SECONDS", 600.0),
            sync_interval_s=_float_env("SIRIUS_SYNC_INTERVAL_SECONDS", 60.0),
            brain_max_steps=_int_env("SIRIUS_BRAIN_MAX_STEPS", 64),
            scan_enabled=_bool_env("SIRIUS_SCAN_ENABLED", True),
            manage_enabled=_bool_env("SIRIUS_MANAGE_ENABLED", True),
            sync_enabled=_bool_env("SIRIUS_SYNC_ENABLED", True),
            reconcile_enabled=_bool_env("SIRIUS_RECONCILE_ENABLED", True),
            overview_enabled=_bool_env("SIRIUS_OVERVIEW_ENABLED", True),
            protection_enabled=_bool_env("SIRIUS_PROTECTION_ENABLED", True),
        )


def _optional_int_env(name: str) -> int | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    return value


def _protocol_env(prefix: str, fallback: str = "chat") -> str:
    raw = (os.getenv(f"{prefix}PROTOCOL") or "").strip().lower() or fallback
    if raw not in ("chat", "responses"):
        raise ValueError(f"{prefix}PROTOCOL must be chat or responses")
    return raw


def _load_llm_providers() -> tuple[LlmProviderConfig, ...]:
    primary = LlmProviderConfig(
        name="primary",
        model=_optional_env("OPENAI_MODEL", "gpt-4o-mini"),
        api_key=_required_env("OPENAI_API_KEY"),
        base_url=os.getenv("OPENAI_BASE_URL", "").strip() or None,
        temperature=_float_env("OPENAI_TEMPERATURE", 0.2)
        if os.getenv("OPENAI_TEMPERATURE", "").strip()
        else 0.2,
        timeout_s=_float_env("OPENAI_TIMEOUT_S", 120.0),
        max_tokens=_optional_int_env("OPENAI_MAX_TOKENS"),
        protocol=_protocol_env("OPENAI_"),
    )
    providers: list[LlmProviderConfig] = [primary]
    indexes = sorted(
        int(match.group(1))
        for name in os.environ
        if (match := re.fullmatch(r"OPENAI_BACKUP_(\d+)_API_KEY", name))
        and int(match.group(1)) > 0
    )
    for index in indexes:
        prefix = f"OPENAI_BACKUP_{index}_"
        key = (os.getenv(f"{prefix}API_KEY") or "").strip()
        if not key:
            continue
        base = (os.getenv(f"{prefix}BASE_URL") or "").strip() or primary.base_url
        model = (os.getenv(f"{prefix}MODEL") or "").strip() or primary.model
        providers.append(
            LlmProviderConfig(
                name=f"backup_{index}",
                model=model,
                api_key=key,
                base_url=base,
                temperature=primary.temperature,
                timeout_s=primary.timeout_s,
                max_tokens=_optional_int_env(f"{prefix}MAX_TOKENS")
                or primary.max_tokens,
                protocol=_protocol_env(prefix, primary.protocol),
            )
        )
    return tuple(providers)


@dataclass(frozen=True, slots=True)
class Settings:
    """Root configuration object (composition root input)."""

    mysql_url: str = field(repr=False)
    binance: BinanceConfig
    llm_providers: tuple[LlmProviderConfig, ...]
    sync: SyncConfig
    schedule: ScheduleConfig
    market: MarketConfig
    risk: RiskConfig
    kline_ttl_s: dict[str, int]
    daily_budget_usd: float
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.mysql_url.strip():
            raise ValueError("MYSQL_URL is required")
        if not self.llm_providers:
            raise ValueError("at least one LLM provider is required")
        if self.daily_budget_usd <= 0:
            raise ValueError("SIRIUS_LLM_DAILY_BUDGET_USD must be greater than zero")

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            mysql_url=_required_env("MYSQL_URL"),
            binance=BinanceConfig.from_env(),
            llm_providers=_load_llm_providers(),
            sync=SyncConfig.from_env(),
            schedule=ScheduleConfig.from_env(),
            market=MarketConfig.from_env(),
            risk=RiskConfig.from_env(),
            kline_ttl_s=_parse_kline_ttl(os.getenv("SIRIUS_KLINE_TTL_S")),
            daily_budget_usd=_float_env("SIRIUS_LLM_DAILY_BUDGET_USD", 2.0),
            log_level=_optional_env("SIRIUS_LOG_LEVEL", "INFO").upper(),
        )

    def describe(self) -> str:
        """Desensitized one-line summary safe for startup logs."""
        providers = ",".join(
            f"{p.name}:{p.model}@{p.base_url or 'default'}" for p in self.llm_providers
        )
        return (
            f"mysql={_masked_mysql_url(self.mysql_url)} "
            f"llm=[{providers}] "
            f"sync={self.sync.symbols} "
            f"schedule={self.schedule.scan_interval_s}/"
            f"{self.schedule.manage_interval_s}/{self.schedule.sync_interval_s} "
            f"pool_min_avg={self.market.min_avg_trade_value_usd} "
            f"risk=[{self.risk.describe()}] "
            f"budget_usd={self.daily_budget_usd} log={self.log_level}"
        )
