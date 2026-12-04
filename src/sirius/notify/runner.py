# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import asyncio
import re
from collections import OrderedDict

from sirius.brain import BrainLoop

from .config import FeishuConfigStore
from .gateway import FeishuGateway


class FeishuRunner:
    """Route Feishu commands and natural language into the shared Brain."""

    MAX_CHAT_LOCKS = 1000

    def __init__(
        self,
        gateway: FeishuGateway,
        brain: BrainLoop,
        config_store: FeishuConfigStore,
    ) -> None:
        self.gateway = gateway
        self.brain = brain
        self.config_store = config_store
        self._chat_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
        gateway.set_message_handler(self.handle_message)

    async def handle_message(
        self, text: str, open_id: str, message_id: str, chat_id: str
    ) -> str | None:
        text = _strip_mentions(text).strip()
        if not text:
            return None
        if not await self._authorized(text, open_id):
            return "当前用户尚未绑定，请先发送 /sethome。"
        lock = self._chat_lock(chat_id or open_id)
        async with lock:
            if text.startswith("/"):
                return await self._handle_command(text, open_id, chat_id)
            result = await self.brain.run(
                "chat",
                prompt=(
                    f"User {open_id} sent this Feishu message. Answer naturally "
                    f"and use tools when an operation is requested:\n{text}"
                ),
            )
            return result.content or result.reason

    async def _authorized(self, text: str, open_id: str) -> bool:
        allowed = await self.config_store.get_allowed_users()
        if open_id in allowed:
            return True
        # Empty allowlist allows only the bootstrap command; /sethome adds the
        # sender, while all other messages remain blocked.
        return not allowed and _command_name(text) == "/sethome"

    async def _handle_command(
        self, text: str, open_id: str, chat_id: str
    ) -> str | None:
        parts = text.split(maxsplit=1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""
        if command == "/ping":
            return "pong"
        if command == "/help":
            return "/sethome 绑定当前会话\n/scan [分析要求]\n/ping"
        if command == "/sethome":
            target = chat_id or open_id
            await self.config_store.set_push_target(target)
            users = await self.config_store.add_allowed_user(open_id)
            self.gateway.add_allowed_user_live(open_id)
            return f"已绑定当前会话为推送目标：{target}（已绑定用户数：{len(users)}）"
        if command == "/scan":
            prompt = argument or "执行一次市场扫描并根据分析结果通过 Tools 行动。"
            result = await self.brain.run("scan", prompt=prompt)
            return result.content or result.reason
        return "未知命令。可用命令：/sethome、/scan、/ping、/help"

    def _chat_lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is not None:
            self._chat_locks.move_to_end(chat_id)
            return lock
        if len(self._chat_locks) >= self.MAX_CHAT_LOCKS:
            self._chat_locks.popitem(last=False)
        lock = asyncio.Lock()
        self._chat_locks[chat_id] = lock
        return lock


def _strip_mentions(text: str) -> str:
    return re.sub(r"^@\S+\s*", "", text)


def _command_name(text: str) -> str:
    return text.split(maxsplit=1)[0].lower() if text.startswith("/") else ""
