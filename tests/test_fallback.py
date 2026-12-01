from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

from aiogram.types import Chat, Message

from bot import texts
from bot.config import Settings
from bot.handlers import fallback, get_routers
from bot.handlers.fallback import unknown_message

SETTINGS = Settings(
    bot_token="123:abc",
    manager_url="https://t.me/manager",
    channel_url="https://t.me/channel",
    pdf_dir=None,
    db_path=None,
    admin_ids=frozenset(),
)


def test_fallback_router_is_last():
    assert get_routers()[-1] is fallback.router


async def test_unknown_message_shows_hint_and_menu():
    message = Message(
        message_id=1, date=datetime.now(UTC), chat=Chat(id=42, type="private"), text="привет"
    )
    with patch.object(Message, "answer", AsyncMock()) as answer:
        await unknown_message(message, SETTINGS)
    answer.assert_awaited_once()
    assert answer.await_args.args[0] == texts.FALLBACK
    assert answer.await_args.kwargs["reply_markup"].inline_keyboard
