from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import EditMessageText, SendMessage

from bot.middleware.autodelete import (
    AutoDeleteSessionMiddleware,
    AutoDeleteState,
    AutoDeleteUpdateMiddleware,
)


class FakeBot:
    def __init__(self):
        self.delete_message = AsyncMock()


def make_session(state, next_id):
    session = AutoDeleteSessionMiddleware(state)
    counter = {"id": next_id}

    async def make_request(bot, method):
        counter["id"] += 1
        return SimpleNamespace(message_id=counter["id"])

    return session, make_request, counter


@pytest.mark.asyncio
async def test_navigation_deletes_previous_screen_and_user_message():
    state = AutoDeleteState()
    bot = FakeBot()
    session, make_request, _ = make_session(state, 100)
    update_mw = AutoDeleteUpdateMiddleware(state)

    async def handler1(event, data):
        await session(make_request, bot, SendMessage(chat_id=7, text="menu"))
        return "ok"

    event1 = SimpleNamespace(
        chat=SimpleNamespace(id=7, type="private"),
        message_id=1,
        from_user=SimpleNamespace(id=7),
    )
    await update_mw(handler1, event1, {"bot": bot, "event_from_user": event1.from_user})
    deleted = {c.kwargs["message_id"] for c in bot.delete_message.await_args_list}
    assert deleted == {1}  # só a mensagem do cliente; tela 101 fica

    async def handler2(event, data):
        await session(make_request, bot, SendMessage(chat_id=7, text="catalogo"))
        return "ok"

    event2 = SimpleNamespace(
        chat=SimpleNamespace(id=7, type="private"),
        message_id=2,
        from_user=SimpleNamespace(id=7),
    )
    await update_mw(handler2, event2, {"bot": bot, "event_from_user": event2.from_user})
    deleted = {c.kwargs["message_id"] for c in bot.delete_message.await_args_list}
    assert deleted == {1, 101, 2}  # tela anterior e mensagem do cliente somem


@pytest.mark.asyncio
async def test_delivery_edit_is_preserved():
    state = AutoDeleteState()
    bot = FakeBot()
    session, make_request, _ = make_session(state, 200)
    update_mw = AutoDeleteUpdateMiddleware(state)
    state.tracked[7] = {201}

    async def handler(event, data):
        await session(
            make_request,
            bot,
            EditMessageText(
                chat_id=7,
                message_id=201,
                text="🧾 Order confirmed! <code>KEY-123</code>",
            ),
        )
        return "ok"

    event = SimpleNamespace(
        message=SimpleNamespace(chat=SimpleNamespace(id=7, type="private")),
        data="buy:1",
        from_user=SimpleNamespace(id=7),
    )
    await update_mw(handler, event, {"bot": bot, "event_from_user": event.from_user})
    bot.delete_message.assert_not_awaited()
    assert 7 not in state.tracked


@pytest.mark.asyncio
async def test_channel_and_outside_broadcast_ignored():
    state = AutoDeleteState()
    bot = FakeBot()
    session, make_request, _ = make_session(state, 300)
    await session(make_request, bot, SendMessage(chat_id=-100123, text="canal"))
    await session(make_request, bot, SendMessage(chat_id=7, text="broadcast"))
    bot.delete_message.assert_not_awaited()
    assert state.tracked == {}
