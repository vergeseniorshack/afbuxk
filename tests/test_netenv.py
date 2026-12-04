# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Tests for core.netenv (SOCKS hygiene, no network)."""

from __future__ import annotations

import os

import pytest

from sirius.core.netenv import sanitize_proxy_env


def test_sanitize_drops_only_socks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("all_proxy", "socks5://127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5h://127.0.0.1:7890")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    sanitize_proxy_env()
    assert "all_proxy" not in os.environ
    assert "ALL_PROXY" not in os.environ
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:7890"


def test_sanitize_keeps_http_all_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:7890")
    monkeypatch.delenv("all_proxy", raising=False)
    sanitize_proxy_env()
    assert os.environ["ALL_PROXY"] == "http://127.0.0.1:7890"
