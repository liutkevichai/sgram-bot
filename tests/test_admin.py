import re
from datetime import UTC, datetime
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
from bot.tg.commands import ADMIN_COMMANDS, USER_COMMANDS, setup_commands
from bot.tg.filters import IsAdmin

ADMIN_ID = 111
SETTINGS = Settings(
    bot_token="123:abc",
    manager_url="https://t.me/manager",
    channel_url="https://t.me/channel",
    pdf_dir=None,
    db_path=None,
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
    dp = Dispatcher(settings=SETTINGS, db=db)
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
        daily=texts.DAILY_STATUS_OFF,
        broad=texts.BROAD_STATUS_LINE_NONE,
        once=texts.ONCE_STATUS_LINE_NONE,
    )


async def test_admin_command_shows_daily_setting(db):
    await db.set_daily_stat(ADMIN_ID, "07:30")
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    assert answer.await_args.args[0] == texts.ADMIN_HELP.format(
        daily=texts.DAILY_STATUS_ON.format(time="07:30"),
        broad=texts.BROAD_STATUS_LINE_NONE,
        once=texts.ONCE_STATUS_LINE_NONE,
    )


async def test_admin_command_shows_broadcast_status(db):
    await db.save_broadcast(
        send_time="12:00",
        days=10,
        exclude_review_gift=True,
        text_html="Привет",
        media_type=None,
        media_file_id=None,
        updated_by=ADMIN_ID,
    )
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    on = texts.BROAD_STATUS_LINE_ON.format(time="12:00", days=10)
    assert f"<b>Регулярная рассылка:</b> {on}\n" in answer.await_args.args[0]

    await db.set_broadcast_enabled(False)
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    assert (
        f"<b>Регулярная рассылка:</b> {texts.BROAD_STATUS_LINE_OFF}\n"
        in (answer.await_args.args[0])
    )


async def test_admin_command_shows_once_status(db):
    await db.save_once(
        send_at=datetime(2026, 12, 31, 9, 0, tzinfo=UTC),  # 12:00 по Москве
        exclude_review_gift=False,
        text_html="С Новым годом",
        media_type=None,
        media_file_id=None,
        created_by=ADMIN_ID,
    )
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    planned = texts.ONCE_STATUS_LINE_PLANNED.format(send_at="31.12.2026 12:00")
    assert answer.await_args.args[0].endswith(planned)

    await db.start_once(datetime(2026, 12, 31, 9, 0, tzinfo=UTC))
    answer = await send_through_bot(make_message(ADMIN_ID, text="/admin"), db)
    assert answer.await_args.args[0].endswith(texts.ONCE_STATUS_LINE_RUNNING)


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


@pytest.mark.parametrize("arg", ["31.02.2026", "1.12.2026", "2026-12-01", "вчера", "daily"])
async def test_stat_day_bad_date(arg):
    # До БД дело не доходит: дата отклоняется раньше.
    answer = await send_through_bot(make_message(ADMIN_ID, text=f"/stat {arg}"))
    assert answer.await_args.args[0] == texts.STAT_BAD_DATE


@pytest.mark.parametrize(
    ("text", "expected"),
    [("/stat_daily", "09:00"), ("/stat_daily 7:30", "07:30"), ("/stat_daily  23:59", "23:59")],
)
async def test_stat_daily_on(db, text, expected):
    answer = await send_through_bot(make_message(ADMIN_ID, text=text), db)
    reply = answer.await_args.args[0]
    assert reply.startswith(f"✅ Ежедневная статистика включена, приходит в {expected} по Москве")
    assert (await db.get_daily_stat(ADMIN_ID)).time == expected


async def test_stat_daily_off(db):
    await db.set_daily_stat(ADMIN_ID, "09:00")
    answer = await send_through_bot(make_message(ADMIN_ID, text="/stat_daily_off"), db)
    assert answer.await_args.args[0] == texts.DAILY_OFF
    assert (await db.get_daily_stat(ADMIN_ID)).time is None


@pytest.mark.parametrize("arg", ["25:00", "9", "9:00 off", "off"])
async def test_stat_daily_bad_args(db, arg):
    answer = await send_through_bot(make_message(ADMIN_ID, text=f"/stat_daily {arg}"), db)
    assert answer.await_args.args[0] == texts.DAILY_BAD_ARGS
    assert await db.get_daily_stat(ADMIN_ID) is None


async def test_stat_daily_hidden_from_non_admin(db):
    answer = await send_through_bot(make_message(222, text="/stat_daily"), db)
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
    assert {c.command for c in ADMIN_COMMANDS} >= {"admin", "stat", "csv", "broad", "broad_once"}


def test_command_names_allowed_by_telegram():
    # Telegram: только строчные латинские буквы, цифры и «_», до 32 символов.
    # С дефисом команда была бы кликабельна лишь до него.
    for c in ADMIN_COMMANDS:
        assert re.fullmatch(r"[a-z0-9_]{1,32}", c.command), c.command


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


@pytest.mark.parametrize(("user_id", "expected_calls"), [(ADMIN_ID, 1), (222, 0)])
async def test_start_shows_admin_commands_only_to_admin(user_id, expected_calls):
    # Админ, впервые написавший боту после запуска, получает меню админ-команд по /start.
    with patch.object(Bot, "set_my_commands", AsyncMock()) as set_cmds:
        answer = await send_through_bot(make_message(user_id, text="/start"))
    answer.assert_awaited_once()
    assert set_cmds.await_count == expected_calls
    if expected_calls:
        assert set_cmds.await_args.args[0] == ADMIN_COMMANDS
        assert set_cmds.await_args.kwargs["scope"] == BotCommandScopeChat(chat_id=ADMIN_ID)
