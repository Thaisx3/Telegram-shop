"""Autodestruição de mensagens do bot da loja por navegação.

A cada interação do cliente em chat privado, as telas anteriores do bot
são apagadas e só fica a tela atual; a mensagem do cliente é apagada após
o processamento. Entrega da compra, confirmação de pagamento e detalhe de
item comprado são preservados. Canal, broadcast e envios fora de uma
interação (ex.: watcher de pagamento, marketing) não são apagados — com
exceção da confirmação de pagamento, que apaga a tela anterior (QR).
Suporte (@Unkiorra_bot) e canal usam HTTP cru fora do aiogram e não são
afetados.
"""

from __future__ import annotations

import logging
import os
from contextvars import ContextVar
from typing import Any

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import (
    CopyMessage,
    EditMessageCaption,
    EditMessageMedia,
    EditMessageText,
    ForwardMessage,
    SendAnimation,
    SendAudio,
    SendDocument,
    SendInvoice,
    SendMessage,
    SendPhoto,
    SendSticker,
    SendVideo,
    SendVoice,
)

logger = logging.getLogger(__name__)

_SEND_METHODS = (
    SendMessage,
    SendPhoto,
    SendDocument,
    SendVideo,
    SendAnimation,
    SendVoice,
    SendAudio,
    SendSticker,
    CopyMessage,
    ForwardMessage,
)
_EDIT_METHODS = (EditMessageText, EditMessageCaption, EditMessageMedia)

# Marcadores de conteúdo que nunca deve ser apagado (entrega/pagamento).
_PRESERVE_MARKERS = (
    "order confirmed",
    "compra realizada",
    "pedido confirmado",
    "pagamento aprovado",
    "pagamento confirmado",
    "saldo creditado",
    "balance topped up",
    "top-up successful",
    "покупка совершена",
    "заказ подтверждён",
    "заказ подтвержден",
    "оплата прошла",
    "баланс пополнен",
)
_PRESERVE_CALLBACK_PREFIXES = ("bought-item:",)
_PRESERVE_CALLBACK_PARTS = ("cart_receipt",)


def _chat_id(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _method_text(method: Any) -> str:
    return (getattr(method, "text", None) or getattr(method, "caption", None) or "").lower()


def _markup_callbacks(method: Any) -> list[str]:
    markup = getattr(method, "reply_markup", None)
    keyboard = getattr(markup, "inline_keyboard", None) or []
    callbacks: list[str] = []
    for row in keyboard:
        for button in row:
            callback_data = getattr(button, "callback_data", None)
            if callback_data:
                callbacks.append(str(callback_data))
    return callbacks


def _is_preserved(method: Any) -> bool:
    if isinstance(method, SendInvoice):
        return True
    text = _method_text(method)
    if any(marker in text for marker in _PRESERVE_MARKERS):
        return True
    for callback_data in _markup_callbacks(method):
        if callback_data.startswith(_PRESERVE_CALLBACK_PREFIXES):
            return True
        if any(part in callback_data for part in _PRESERVE_CALLBACK_PARTS):
            return True
    return False


class AutoDeleteState:
    """Estado compartilhado entre o middleware de update e o de sessão."""

    def __init__(self, admin_ids: set[int] | None = None) -> None:
        self.admin_ids = admin_ids or set()
        self.tracked: dict[int, set[int]] = {}
        self._active: ContextVar[dict[str, Any] | None] = ContextVar(
            "autodelete_active", default=None
        )

    @property
    def enabled(self) -> bool:
        return os.getenv("AUTO_DELETE_ENABLED", "true").strip().lower() not in {
            "0",
            "false",
            "no",
            "off",
        }

    def begin(self, chat_id: int, preserve_all: bool = False) -> Any:
        context: dict[str, Any] = {
            "chat_id": chat_id,
            "current": set(),
            "preserved": set(),
            "preserve_all": preserve_all,
        }
        return self._active.set(context)

    def reset(self, token: Any) -> None:
        self._active.reset(token)

    def active_context(self) -> dict[str, Any] | None:
        return self._active.get()

    async def _delete(self, bot: Any, chat_id: int, message_ids: set[int]) -> None:
        for message_id in message_ids:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=message_id)
            except Exception:  # já apagada, antiga demais, sem permissão etc.
                logger.debug(
                    "autodelete: não apagou chat=%s msg=%s", chat_id, message_id
                )

    async def finalize(self, bot: Any, context: dict[str, Any]) -> None:
        chat_id = context["chat_id"]
        current: set[int] = context["current"]
        preserved: set[int] = context["preserved"]
        if not current and not preserved:
            return  # handler não mostrou tela nova: mantém a atual
        previous = self.tracked.get(chat_id, set())
        await self._delete(bot, chat_id, previous - current - preserved)
        remaining = current - preserved
        if remaining:
            self.tracked[chat_id] = remaining
        else:
            self.tracked.pop(chat_id, None)

    async def note_outside_preserved(self, bot: Any, chat_id: int) -> None:
        """Confirmação de pagamento fora de interação apaga a tela do QR."""
        previous = self.tracked.pop(chat_id, set())
        await self._delete(bot, chat_id, previous)


class AutoDeleteSessionMiddleware(BaseRequestMiddleware):
    def __init__(self, state: AutoDeleteState) -> None:
        self.state = state

    async def __call__(self, make_request, bot, method):  # type: ignore[override]
        result = await make_request(bot, method)
        try:
            self._note(bot, method, result)
        except Exception:
            logger.exception("autodelete: erro ao registrar envio")
        return result

    def _note(self, bot: Any, method: Any, result: Any) -> None:
        if not self.state.enabled:
            return
        if not isinstance(method, _SEND_METHODS + _EDIT_METHODS + (SendInvoice,)):
            return
        chat_id = _chat_id(getattr(method, "chat_id", None))
        if chat_id is None or chat_id <= 0 or chat_id in self.state.admin_ids:
            return  # canal/grupo/admin ficam fora
        message_id = getattr(result, "message_id", None) or getattr(
            method, "message_id", None
        )
        if not message_id:
            return
        preserved = _is_preserved(method)
        context = self.state.active_context()
        if context is not None and context["chat_id"] == chat_id:
            context["current"].add(int(message_id))
            if preserved or context["preserve_all"]:
                context["preserved"].add(int(message_id))
        elif preserved and isinstance(method, _SEND_METHODS):
            # Pagamento aprovado pelo watcher: preserva a confirmação e
            # apaga a tela anterior (ex.: QR Pix).
            import asyncio

            asyncio.get_running_loop().create_task(
                self.state.note_outside_preserved(bot, chat_id)
            )
        # Envio fora de interação e sem marcador (broadcast/marketing):
        # não rastreia e não apaga.


class AutoDeleteUpdateMiddleware(BaseMiddleware):
    def __init__(self, state: AutoDeleteState) -> None:
        self.state = state

    async def __call__(self, handler, event, data):  # type: ignore[override]
        if not self.state.enabled:
            return await handler(event, data)
        chat = getattr(event, "chat", None)
        message = event if chat is not None else getattr(event, "message", None)
        if chat is None and message is not None:
            chat = getattr(message, "chat", None)
        chat_id = _chat_id(getattr(chat, "id", None))
        user = data.get("event_from_user") or getattr(event, "from_user", None)
        user_id = _chat_id(getattr(user, "id", None))
        if (
            chat_id is None
            or chat_id <= 0
            or getattr(chat, "type", "private") != "private"
            or user_id in self.state.admin_ids
        ):
            return await handler(event, data)
        callback_data = str(getattr(event, "data", "") or "")
        preserve_all = callback_data.startswith(_PRESERVE_CALLBACK_PREFIXES)
        token = self.state.begin(chat_id, preserve_all=preserve_all)
        context = self.state.active_context()
        try:
            return await handler(event, data)
        finally:
            self.state.reset(token)
            bot = data.get("bot")
            if bot is not None and context is not None:
                await self.state.finalize(bot, context)
                # Apaga a mensagem do cliente após processar (só Message,
                # não callback). Falha é ignorada.
                if chat is not None and getattr(event, "message_id", None):
                    await self.state._delete(bot, chat_id, {int(event.message_id)})
