from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommandScopeChat, BotCommandScopeDefault, Chat, Message, User

from bot.commands import ADMIN_COMMANDS, USER_COMMANDS, setup_commands
from bot.config import Settings
from bot.filters import IsAdmin
from bot.handlers import admin, fallback, get_routers

ADMIN_ID = 111
SETTINGS = Settings(
    bot_token="123:abc",
    manager_url="https://t.me/manager",
    channel_url="https://t.me/channel",
    pdf_dir=None,
    db_path=None,
    admin_ids=frozenset({ADMIN_ID}),
)


def make_message(user_id: int, chat_type: str = "private") -> Message:
    return Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=user_id, type=chat_type),
        from_user=User(id=user_id, is_bot=False, first_name="Тест"),
        text="/admin",
    )


async def test_is_admin_passes_admin():
    assert await IsAdmin()(make_message(ADMIN_ID), SETTINGS)


async def test_is_admin_rejects_other_user():
    assert not await IsAdmin()(make_message(222), SETTINGS)


async def test_is_admin_rejects_group_chat():
    assert not await IsAdmin()(make_message(ADMIN_ID, chat_type="group"), SETTINGS)


def test_admin_router_before_fallback():
    routers = get_routers()
    assert routers.index(admin.router) < routers.index(fallback.router)


def test_admin_commands_include_user_commands():
    assert ADMIN_COMMANDS[: len(USER_COMMANDS)] == USER_COMMANDS
    assert {c.command for c in ADMIN_COMMANDS} >= {"admin", "stat", "csv"}


async def test_setup_commands_sets_default_and_admin_scopes():
    bot = MagicMock(set_my_commands=AsyncMock())
    await setup_commands(bot, frozenset({ADMIN_ID}))
    calls = bot.set_my_commands.await_args_list
    assert calls[0].args[0] == USER_COMMANDS
    assert isinstance(calls[0].kwargs["scope"], BotCommandScopeDefault)
    assert calls[1].args[0] == ADMIN_COMMANDS
    assert calls[1].kwargs["scope"] == BotCommandScopeChat(chat_id=ADMIN_ID)


async def test_setup_commands_survives_chat_not_found(caplog):
    def fake_set(commands, scope):
        if isinstance(scope, BotCommandScopeChat) and scope.chat_id == 1:
            raise TelegramBadRequest(method=MagicMock(), message="Bad Request: chat not found")

    bot = MagicMock(set_my_commands=AsyncMock(side_effect=fake_set))
    await setup_commands(bot, frozenset({1, 2}))
    # Админ 1 не писал боту — предупреждение в лог, админ 2 всё равно получает меню.
    assert bot.set_my_commands.await_count == 3
    assert "chat not found" in caplog.text
