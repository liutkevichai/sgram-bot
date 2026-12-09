from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    BotCommandScopeChat,
    BotCommandScopeDefault,
    Chat,
    Message,
    Update,
    User,
)

from bot import texts
from bot.config import Settings
from bot.db import Database
from bot.handlers import admin, fallback, get_routers
from bot.services.manager import ManagerAccount
from bot.tg.commands import ADMIN_COMMANDS, USER_COMMANDS, setup_commands
from bot.tg.filters import IsAdmin

ADMIN_ID = 111
SETTINGS = Settings(
    bot_token="123:abc",
    manager_url="https://t.me/manager",
    channel_url="https://t.me/channel",
    pdf_dir=None,
    # Файла сессии менеджера по этому пути нет: аккаунт менеджера не подключён.
    db_path=Path("no-such-dir/bot.db"),
    admin_ids=frozenset({ADMIN_ID}),
)


def make_message(user_id: int, chat_type: str = "private", text: str = "/admin") -> Message:
    return Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=user_id, type=chat_type),
        from_user=User(id=user_id, is_bot=False, first_name="Тест"),
        text=text,
    )


async def send_through_bot(message: Message, db: Database | None = None) -> AsyncMock:
    """Прогоняет сообщение через диспетчер со всеми роутерами бота, как при реальной работе.

    Возвращает заглушку Message.answer: по ней видно, что бот ответил. В сеть ничего не уходит.
    """
    # Аккаунт менеджера не настроен (нет TELEGRAM_API_ID/HASH) — Telethon в тестах не нужен.
    dp = Dispatcher(settings=SETTINGS, db=db, manager=ManagerAccount(SETTINGS, db))
    dp.include_routers(*get_routers())
    bot = Bot(token="123:abc")
    try:
        with patch.object(Message, "answer", AsyncMock()) as answer:
            await dp.feed_update(bot, Update(update_id=1, message=message))
    finally:
        # Роутеры — общие объекты модулей, а aiogram не даёт подключить роутер второй раз.
        # Отцепляем их, чтобы следующий тест мог собрать диспетчер заново.
        for router in get_routers():
            router._parent_router = None
    return answer


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


async def test_admin_command_shows_help(db):
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    answer.assert_awaited_once()
    assert answer.await_args.args[0] == texts.ADMIN_HELP.format(
        daily=texts.DAILY_STATUS_OFF, manager=texts.MANAGER_STATUS_NOT_CONFIGURED
    )


async def test_admin_command_shows_daily_setting(db):
    await db.set_daily_stat(ADMIN_ID, "07:30")
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    assert answer.await_args.args[0] == texts.ADMIN_HELP.format(
        daily=texts.DAILY_STATUS_ON.format(time="07:30"),
        manager=texts.MANAGER_STATUS_NOT_CONFIGURED,
    )


async def test_stat_command(tmp_path):
    db = await Database.connect(tmp_path / "bot.db")
    try:
        await db.add_user(500, "buyer")
        answer = await send_through_bot(make_message(ADMIN_ID, text="/stat"), db)
    finally:
        await db.close()
    text = answer.await_args.args[0]
    assert text.startswith("📊 <b>Статистика бота</b>")
    assert "Пользователей: 1" in text


async def test_stat_day_command(tmp_path):
    db = await Database.connect(tmp_path / "bot.db")
    try:
        answer = await send_through_bot(make_message(ADMIN_ID, text="/stat 01.12.2026"), db)
    finally:
        await db.close()
    assert answer.await_args.args[0].startswith("📊 <b>Статистика бота на 01.12.2026</b>")


@pytest.mark.parametrize("arg", ["31.02.2026", "1.12.2026", "2026-12-01", "вчера"])
async def test_stat_day_bad_date(arg):
    # До БД дело не доходит: дата отклоняется раньше.
    answer = await send_through_bot(make_message(ADMIN_ID, text=f"/stat {arg}"))
    assert answer.await_args.args[0] == texts.STAT_BAD_DATE


@pytest.mark.parametrize(
    ("text", "expected"),
    [("/stat daily", "09:00"), ("/stat daily 7:30", "07:30"), ("/stat Daily 23:59", "23:59")],
)
async def test_stat_daily_on(db, text, expected):
    answer = await send_through_bot(make_message(ADMIN_ID, text=text), db)
    reply = answer.await_args.args[0]
    assert reply.startswith(f"✅ Ежедневная статистика включена, приходит в {expected} по Москве")
    assert (await db.get_daily_stat(ADMIN_ID)).time == expected


async def test_stat_daily_off(db):
    await db.set_daily_stat(ADMIN_ID, "09:00")
    answer = await send_through_bot(make_message(ADMIN_ID, text="/stat daily OFF"), db)
    assert answer.await_args.args[0] == texts.DAILY_OFF
    assert (await db.get_daily_stat(ADMIN_ID)).time is None


@pytest.mark.parametrize("arg", ["daily 25:00", "daily 9", "daily 9:00 off", "dailyx"])
async def test_stat_daily_bad_args(db, arg):
    answer = await send_through_bot(make_message(ADMIN_ID, text=f"/stat {arg}"), db)
    assert answer.await_args.args[0] == texts.DAILY_BAD_ARGS
    assert await db.get_daily_stat(ADMIN_ID) is None


async def test_stat_daily_hidden_from_non_admin(db):
    answer = await send_through_bot(make_message(222, text="/stat daily"), db)
    assert answer.await_args.args[0] == texts.FALLBACK
    assert await db.get_daily_stat(222) is None


async def test_stat_command_hidden_from_non_admin():
    answer = await send_through_bot(make_message(222, text="/stat"))
    assert answer.await_args.args[0] == texts.FALLBACK


@pytest.mark.parametrize(
    ("user_id", "chat_type"),
    [(222, "private"), (ADMIN_ID, "group")],
    ids=["not-admin", "admin-in-group"],
)
async def test_admin_command_hidden_from_others(user_id, chat_type):
    answer = await send_through_bot(make_message(user_id, chat_type, text="/admin"))
    if chat_type == "private":
        # Не-админ получает обычный ответ на непонятное сообщение, как будто команды нет.
        assert answer.await_args.args[0] == texts.FALLBACK
    else:
        # В группе бот молчит: fallback отвечает только в личном чате.
        answer.assert_not_awaited()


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
    assert {c.command for c in ADMIN_COMMANDS} >= {
        "admin",
        "stat",
        "csv",
        "manager_login",
        "manager_logout",
        "cancel",
    }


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


async def test_manager_login_not_configured(db):
    answer = await send_through_bot(make_message(ADMIN_ID, text="/manager_login"), db)
    assert answer.await_args.args[0] == texts.MANAGER_NOT_CONFIGURED


async def test_manager_logout_not_connected(db):
    answer = await send_through_bot(make_message(ADMIN_ID, text="/manager_logout"), db)
    assert answer.await_args.args[0] == texts.MANAGER_LOGOUT_NOT_CONNECTED


async def test_cancel_nothing(db):
    answer = await send_through_bot(make_message(ADMIN_ID, text="/cancel"), db)
    assert answer.await_args.args[0] == texts.NOTHING_TO_CANCEL


async def test_manager_commands_hidden_from_non_admin(db):
    for command in ("/manager_login", "/manager_logout", "/cancel"):
        answer = await send_through_bot(make_message(222, text=command), db)
        assert answer.await_args.args[0] == texts.FALLBACK
