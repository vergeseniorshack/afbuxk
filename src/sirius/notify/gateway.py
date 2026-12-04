# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any

logger = logging.getLogger(__name__)

MessageHandler = Callable[[str, str, str, str], Awaitable[str | None]]

_lark: Any | None = None
_event_dispatcher: Any | None = None
_ws_client_type: Any | None = None


def _load_lark() -> bool:
    global _lark, _event_dispatcher, _ws_client_type
    if _lark is not None:
        return True
    try:
        import lark_oapi as lark
        from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
        from lark_oapi.ws import Client as FeishuWSClient
    except ImportError:
        return False
    _lark = lark
    _event_dispatcher = EventDispatcherHandler
    _ws_client_type = FeishuWSClient
    return True


class FeishuGateway:
    """Feishu/Lark WebSocket gateway with deduplication and reply support."""

    MAX_MESSAGE_LENGTH = 8000
    SEEN_TTL_SECONDS = 24 * 60 * 60

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        domain: str = "feishu",
        allowed_users: set[str] | None = None,
        encrypt_key: str = "",
        verification_token: str = "",
    ) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.domain = domain.lower()
        self.allowed_users = set(allowed_users or ())
        self.encrypt_key = encrypt_key
        self.verification_token = verification_token
        self._client: Any | None = None
        self._ws_client: Any | None = None
        self._ws_future: asyncio.Future[Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._handler: MessageHandler | None = None
        self._running = False
        self._seen: dict[str, float] = {}

    def set_message_handler(self, handler: MessageHandler) -> None:
        self._handler = handler

    def add_allowed_user_live(self, open_id: str) -> None:
        if open_id.strip():
            self.allowed_users.add(open_id.strip())

    async def start(self) -> None:
        if self._running:
            return
        if not _load_lark():
            raise RuntimeError("lark-oapi is required for Feishu WebSocket")
        if not self.app_id or not self.app_secret:
            raise ValueError("Feishu app_id and app_secret are required")
        if self.domain not in {"feishu", "lark"}:
            raise ValueError("Feishu domain must be feishu or lark")

        lark = _lark
        dispatcher = _event_dispatcher
        ws_client_type = _ws_client_type
        assert lark is not None and dispatcher is not None
        assert ws_client_type is not None
        builder = (
            lark.Client.builder()
            .app_id(self.app_id)
            .app_secret(self.app_secret)
            .log_level(lark.LogLevel.ERROR)
        )
        builder = builder.domain(
            lark.LARK_DOMAIN if self.domain == "lark" else lark.FEISHU_DOMAIN
        )
        self._client = builder.build()

        def _ignore(_data: Any) -> None:
            return None

        event_handler = (
            dispatcher.builder(self.encrypt_key, self.verification_token)
            .register_p2_im_message_receive_v1(self._on_message_received)
            .register_p2_im_message_reaction_created_v1(_ignore)
            .register_p2_im_message_reaction_deleted_v1(_ignore)
            .build()
        )
        sdk_domain = lark.LARK_DOMAIN if self.domain == "lark" else lark.FEISHU_DOMAIN
        self._ws_client = ws_client_type(
            app_id=self.app_id,
            app_secret=self.app_secret,
            log_level=lark.LogLevel.ERROR,
            event_handler=event_handler,
            domain=sdk_domain,
            auto_reconnect=True,
        )
        self._loop = asyncio.get_running_loop()
        self._running = True
        self._ws_future = self._loop.run_in_executor(None, self._run_ws_thread)

    def _run_ws_thread(self) -> None:
        import lark_oapi.ws.client as ws_client_module

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        ws_client_module.loop = loop
        ws_client = self._ws_client
        try:
            if ws_client is not None:
                ws_client.start()
        except Exception:
            logger.exception("Feishu WebSocket stopped unexpectedly")

    async def stop(self) -> None:
        self._running = False
        if self._ws_client is not None:
            # lark-oapi ws Client has no stop(): its start() blocks on the
            # module-level loop, so stopping that loop ends the WS thread.
            try:
                import lark_oapi.ws.client as ws_client_module

                ws_loop = getattr(ws_client_module, "loop", None)
                if ws_loop is not None and not ws_loop.is_closed():
                    ws_loop.call_soon_threadsafe(ws_loop.stop)
            except Exception:
                logger.warning("Failed to stop Feishu WebSocket", exc_info=True)
        if self._ws_future is not None:
            try:
                await self._ws_future
            except Exception:
                logger.warning("Feishu WebSocket thread stopped with an error")
        self._ws_client = None
        self._ws_future = None

    def _on_message_received(self, data: Any) -> None:
        if not self._running or self._loop is None:
            return
        future = asyncio.run_coroutine_threadsafe(
            self._handle_message(data), self._loop
        )
        future.add_done_callback(_consume_future)

    async def _handle_message(self, data: Any) -> None:
        event = getattr(data, "event", None)
        message = getattr(event, "message", None)
        sender = getattr(event, "sender", None)
        if message is None or sender is None:
            return
        message_id = str(getattr(message, "message_id", "") or "")
        if not message_id or self._is_duplicate(message_id):
            return
        sender_id = getattr(getattr(sender, "sender_id", None), "open_id", None)
        sender_id = str(sender_id or "")
        if not self._authorized(sender_id):
            return
        text = self.extract_text(message)
        if not text or self._handler is None:
            return
        chat_id = str(getattr(message, "chat_id", "") or "")
        # 敲键盘表情：处理中 Typing 指示，参考 hermes/bak
        reaction_id = await self.add_reaction(message_id, "Typing")
        done = asyncio.Event()

        async def _processing_nudge() -> None:
            try:
                await asyncio.wait_for(done.wait(), timeout=8)
            except asyncio.TimeoutError:
                try:
                    await self.send_text("⏳ 处理中，请稍候…", chat_id or sender_id)
                except Exception:
                    pass

        nudge = asyncio.create_task(_processing_nudge())
        try:
            reply = await self._handler(text, sender_id, message_id, chat_id)
            if reply:
                await self.send_text(reply, chat_id or sender_id, message_id=message_id)
        except Exception:
            logger.exception("Feishu message handler failed for %s", message_id)
            await self.send_text(
                "处理消息时发生错误，请稍后重试。", chat_id or sender_id
            )
        finally:
            done.set()
            nudge.cancel()
            if reaction_id:
                await self.remove_reaction(message_id, reaction_id)

    def _authorized(self, open_id: str) -> bool:
        # An empty allowlist is bootstrap mode; /sethome is the only command
        # that can establish the first trusted user, enforced by the runner.
        return not self.allowed_users or open_id in self.allowed_users

    def _is_duplicate(self, message_id: str) -> bool:
        now = monotonic()
        self._seen = {
            key: value
            for key, value in self._seen.items()
            if now - value < self.SEEN_TTL_SECONDS
        }
        if message_id in self._seen:
            return True
        self._seen[message_id] = now
        return False

    @staticmethod
    def extract_text(message: Any) -> str:
        raw = getattr(message, "content", "") or ""
        if not isinstance(raw, str):
            return str(raw).strip()
        try:
            content = json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip()
        msg_type = str(getattr(message, "message_type", "") or "")
        if msg_type == "text":
            return str(content.get("text", "")).strip()
        if msg_type == "post":
            parts: list[str] = []
            for line in content.get("content", []):
                for segment in line:
                    if isinstance(segment, dict) and segment.get("tag") == "text":
                        parts.append(str(segment.get("text", "")))
            return "\n".join(part for part in parts if part).strip()
        return str(content.get("text", "")).strip() if isinstance(content, dict) else ""

    async def send_text(
        self,
        text: str,
        receive_id: str,
        *,
        message_id: str | None = None,
    ) -> bool:
        if not receive_id or self._client is None:
            return False
        chunks = _chunk_text(text, self.MAX_MESSAGE_LENGTH)
        for index, chunk in enumerate(chunks):
            if not await self._send_text_chunk(
                chunk,
                receive_id,
                message_id=message_id if index == 0 else None,
            ):
                return False
        return True

    async def add_reaction(
        self, message_id: str, emoji_type: str = "Typing"
    ) -> str | None:
        client = self._client
        if not client or not message_id:
            return None
        try:
            from lark_oapi.api.im.v1 import (
                CreateMessageReactionRequest,
                CreateMessageReactionRequestBody,
            )

            body = (
                CreateMessageReactionRequestBody.builder()
                .reaction_type({"emoji_type": emoji_type})
                .build()
            )
            request = (
                CreateMessageReactionRequest.builder()
                .message_id(message_id)
                .request_body(body)
                .build()
            )
            resp = await asyncio.to_thread(
                client.im.v1.message_reaction.create, request
            )
            ok = getattr(resp, "success", None)
            ok = ok() if callable(ok) else bool(ok)
            if ok:
                data = getattr(resp, "data", None)
                return getattr(data, "reaction_id", None)
            logger.warning(
                "add reaction failed: code=%s msg=%s",
                getattr(resp, "code", None),
                getattr(resp, "msg", None),
            )
        except Exception:
            logger.debug("add reaction error", exc_info=True)
        return None

    async def remove_reaction(self, message_id: str, reaction_id: str) -> bool:
        client = self._client
        if not client or not message_id or not reaction_id:
            return False
        try:
            from lark_oapi.api.im.v1 import DeleteMessageReactionRequest

            request = (
                DeleteMessageReactionRequest.builder()
                .message_id(message_id)
                .reaction_id(reaction_id)
                .build()
            )
            resp = await asyncio.to_thread(
                client.im.v1.message_reaction.delete, request
            )
            ok = getattr(resp, "success", None)
            return bool(ok() if callable(ok) else ok)
        except Exception:
            logger.debug("remove reaction error", exc_info=True)
            return False

    async def send_card(self, card: dict[str, Any], receive_id: str) -> bool:
        client = self._client
        if not receive_id or client is None:
            return False
        try:
            from lark_oapi.api.im.v1 import (
                CreateMessageRequest,
                CreateMessageRequestBody,
            )

            receive_id_type = "open_id" if receive_id.startswith("ou_") else "chat_id"
            body = (
                CreateMessageRequestBody.builder()
                .receive_id(receive_id)
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            request = (
                CreateMessageRequest.builder()
                .receive_id_type(receive_id_type)
                .request_body(body)
                .build()
            )
            response = await asyncio.to_thread(client.im.v1.message.create, request)
            success = getattr(response, "success", False)
            return bool(success() if callable(success) else success)
        except Exception:
            logger.exception("Failed to send Feishu card")
            return False

    async def _send_text_chunk(
        self, text: str, receive_id: str, *, message_id: str | None
    ) -> bool:
        client = self._client
        if client is None:
            return False
        try:
            from lark_oapi.api.im.v1 import (
                CreateMessageRequest,
                CreateMessageRequestBody,
                ReplyMessageRequest,
                ReplyMessageRequestBody,
            )

            if message_id:
                body = (
                    ReplyMessageRequestBody.builder()
                    .msg_type("text")
                    .content(json.dumps({"text": text}, ensure_ascii=False))
                    .build()
                )
                request = (
                    ReplyMessageRequest.builder()
                    .message_id(message_id)
                    .request_body(body)
                    .build()
                )
                response = await asyncio.to_thread(client.im.v1.message.reply, request)
            else:
                receive_id_type = (
                    "open_id" if receive_id.startswith("ou_") else "chat_id"
                )
                body = (
                    CreateMessageRequestBody.builder()
                    .receive_id(receive_id)
                    .msg_type("text")
                    .content(json.dumps({"text": text}, ensure_ascii=False))
                    .build()
                )
                request = (
                    CreateMessageRequest.builder()
                    .receive_id_type(receive_id_type)
                    .request_body(body)
                    .build()
                )
                response = await asyncio.to_thread(client.im.v1.message.create, request)
            success = getattr(response, "success", False)
            return bool(success() if callable(success) else success)
        except Exception:
            logger.exception("Failed to send Feishu message")
            return False


def _consume_future(future: Any) -> None:
    try:
        future.result()
    except Exception:
        logger.exception("Feishu inbound message task failed")


def _chunk_text(text: str, max_length: int) -> list[str]:
    if len(text) <= max_length:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if current and len(current) + len(line) > max_length:
            chunks.append(current)
            current = ""
        while len(line) > max_length:
            chunks.append(line[:max_length])
            line = line[max_length:]
        current += line
    if current:
        chunks.append(current)
    return chunks
