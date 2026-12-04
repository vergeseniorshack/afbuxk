# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Structured logging with trace propagation and audit events.

Audit schema (frozen, see DEV_PLAN I2): ts / level / trace_id / module /
event / symbol / model / prompt_tokens / completion_tokens / cached_tokens /
cost_usd / latency_ms / tool / success / error_code. No other field names.
"""

from __future__ import annotations

import contextvars
import json
import logging
import logging.config
import os
import pathlib
from typing import Any

trace_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar(
    "trace_id", default="-"
)
request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-"
)

AUDIT_EVENTS = frozenset(
    {
        "llm_call",
        "tool_call",
        "brain_decision",
        "sync_result",
    }
)

_AUDIT_FIELDS = frozenset(
    {
        "symbol",
        "model",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "cost_usd",
        "latency_ms",
        "tool",
        "success",
        "error_code",
    }
)


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        setattr(record, "trace_id", trace_id_ctx.get("-"))
        setattr(record, "request_id", request_id_ctx.get("-"))
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S.%f")[:-3],
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "trace_id": getattr(record, "trace_id", "-"),
        }
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging() -> None:
    level = os.getenv("SIRIUS_LOG_LEVEL", "INFO").upper()
    log_file = os.getenv("SIRIUS_LOG_FILE", "")
    log_json = os.getenv("SIRIUS_LOG_JSON", "false").lower() in ("1", "true", "yes")

    handlers: dict[str, Any] = {
        "console": {
            "class": "logging.StreamHandler",
            "level": level,
            "formatter": "json" if log_json else "standard",
            "stream": "ext://sys.stdout",
            "filters": ["context"],
        }
    }
    if log_file:
        pathlib.Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "level": level,
            "formatter": "json",
            "filename": log_file,
            "maxBytes": 20 * 1024 * 1024,
            "backupCount": 10,
            "encoding": "utf-8",
            "filters": ["context"],
        }

    config: dict[str, Any] = {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"context": {"()": ContextFilter}},
        "formatters": {
            "standard": {
                "format": (
                    "%(asctime)s %(levelname)s %(name)s [%(trace_id)s]: %(message)s"
                ),
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
            "json": {"()": JsonFormatter},
        },
        "handlers": handlers,
        "root": {"level": level, "handlers": list(handlers.keys())},
        "loggers": {
            "sirius": {
                "level": level,
                "handlers": list(handlers.keys()),
                "propagate": False,
            },
            "apscheduler": {
                "level": "WARNING",
                "handlers": list(handlers.keys()),
                "propagate": False,
            },
            "httpx": {
                "level": "WARNING",
                "handlers": list(handlers.keys()),
                "propagate": False,
            },
        },
    }
    logging.config.dictConfig(config)


def audit_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    """Emit one greppable audit line with the frozen field schema.

    Unknown fields are dropped (never invent field names); the record's
    ``trace_id`` comes from :data:`trace_id_ctx`.
    """
    if event not in AUDIT_EVENTS:
        raise ValueError(f"unknown audit event: {event!r}")
    payload: dict[str, Any] = {"event": event, "trace_id": trace_id_ctx.get("-")}
    for key in sorted(_AUDIT_FIELDS):
        if key in fields and fields[key] is not None:
            payload[key] = fields[key]
    logger.info("audit %s", json.dumps(payload, ensure_ascii=False, default=str))
