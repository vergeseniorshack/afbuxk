"""Feishu binding state (credentials, push target, allowlist)."""

from __future__ import annotations

import os
from typing import Any


class FeishuConfigStore:
    """Persist Feishu credentials and chat binding in the settings table."""

    def __init__(self, store: Any) -> None:
        self._store = store

    async def save_credentials(
        self, app_id: str, app_secret: str, domain: str = "feishu"
    ) -> None:
        await self._store.put("feishu_app_id", app_id)
        await self._store.put("feishu_app_secret", app_secret)
        await self._store.put("feishu_domain", domain)

    async def get_app_id(self) -> str:
        return (
            await self._store.get("feishu_app_id")
            or os.getenv("FEISHU_APP_ID", "").strip()
        )

    async def get_app_secret(self) -> str:
        return (
            await self._store.get("feishu_app_secret")
            or os.getenv("FEISHU_APP_SECRET", "").strip()
        )

    async def get_domain(self) -> str:
        value = await self._store.get("feishu_domain")
        return (value or os.getenv("FEISHU_DOMAIN", "feishu")).strip().lower()

    async def get_push_target(self) -> str:
        return (
            await self._store.get("feishu_push_target")
            or os.getenv("FEISHU_HOME_CHANNEL", "").strip()
        )

    async def set_push_target(self, target: str) -> None:
        await self._store.put("feishu_push_target", target)

    async def get_allowed_users(self) -> set[str]:
        value = await self._store.get("feishu_allowed_users")
        raw = value if value is not None else os.getenv("FEISHU_ALLOWED_USERS", "")
        return {item.strip() for item in raw.split(",") if item.strip()}

    async def add_allowed_user(self, open_id: str) -> set[str]:
        users = await self.get_allowed_users()
        users.add(open_id)
        await self._store.put("feishu_allowed_users", ",".join(sorted(users)))
        return users


class FeishuConfig:
    """Validated binding used to build the gateway (secrets stay out of repr)."""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        *,
        domain: str = "feishu",
        allowed_users: set[str] | None = None,
    ) -> None:
        if not app_id.strip() or not app_secret.strip():
            raise ValueError("Feishu app_id and app_secret are required")
        if domain not in ("feishu", "lark"):
            raise ValueError("Feishu domain must be feishu or lark")
        self.app_id = app_id
        self.app_secret = app_secret
        self.domain = domain
        self.allowed_users = allowed_users or set()

    def __repr__(self) -> str:
        return (
            f"FeishuConfig(domain={self.domain!r}, "
            f"allowed_users={len(self.allowed_users)})"
        )
