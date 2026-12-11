"""Ежедневный отчёт /stat_daily: разбор команды, «пора ли отправлять», отправка админам."""

from datetime import UTC, date, datetime, time
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError

from bot.config import Settings
from bot.db import Database
from bot.services.daily_stat import (
    enable_daily_stat,
    is_due,
    next_report_date,
    parse_daily_args,
    send_daily_reports,
)
from bot.timeutil import MSK


def msk(hour: int, minute: int = 0, day: int = 8) -> datetime:
    """Момент `day`.12.2026 hour:minute по Москве, выраженный в UTC."""
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).astimezone(UTC)


TODAY = date(2026, 12, 8)
YESTERDAY = date(2026, 12, 7)


def make_settings(*admin_ids: int) -> Settings:
    return Settings(
        bot_token="123:abc",
        manager_url="https://t.me/manager",
        channel_url="https://t.me/channel",
        pdf_dir=None,
        db_path=None,
        admin_ids=frozenset(admin_ids),
    )


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


def test_msk_helper():
    assert msk(9) == datetime(2026, 12, 8, 6, 0, tzinfo=UTC)
    assert msk(0, 30) == datetime(2026, 12, 7, 21, 30, tzinfo=UTC)


# --- Разбор параметров ---


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (None, time(9, 0)),
        ("", time(9, 0)),
        ("7:30", time(7, 30)),
        ("07:30", time(7, 30)),
        (" 23:59 ", time(23, 59)),
        ("0:00", time(0, 0)),
    ],
)
def test_parse_daily_args(args, expected):
    assert parse_daily_args(args) == expected


@pytest.mark.parametrize("args", ["off", "24:00", "9:60", "9", "9.30", "9:00 x"])
def test_parse_daily_args_rejects(args):
    with pytest.raises(ValueError):
        parse_daily_args(args)


# --- Пора ли отправлять ---


def test_not_due_before_time():
    assert not is_due(time(9, 0), YESTERDAY, msk(8, 59))


def test_due_at_time():
    assert is_due(time(9, 0), YESTERDAY, msk(9, 0))


def test_due_never_sent_before():
    assert is_due(time(9, 0), None, msk(9, 0))


def test_not_due_when_already_sent_today():
    assert not is_due(time(9, 0), TODAY, msk(9, 30))


def test_due_catch_up_later_same_day():
    # Бот был выключен в 09:00 и включился в 09:20 — отчёт приходит сразу.
    assert is_due(time(9, 0), YESTERDAY, msk(9, 20))
    # …и даже поздно вечером, если за сегодня его ещё не было.
    assert is_due(time(9, 0), date(2026, 12, 1), msk(23, 50))


def test_day_is_moscow_day():
    # 00:30 МСК 08.12 = 21:30 UTC 07.12: по Москве уже новый день, отчёт за 07.12 не мешает.
    assert is_due(time(0, 0), YESTERDAY, msk(0, 30))


def test_next_report_date():
    assert next_report_date(YESTERDAY, msk(10)) == TODAY
    assert next_report_date(TODAY, msk(10)) == date(2026, 12, 9)


# --- Включение ---


async def test_enable_time_later_today(db):
    assert await enable_daily_stat(db, 1, time(15, 0), msk(10)) == TODAY
    setting = await db.get_daily_stat(1)
    assert (setting.time, setting.last_date) == ("15:00", None)


async def test_enable_time_already_passed_starts_tomorrow(db):
    # Включили в 10:00 на 09:00 — не присылать «догоняющий» отчёт сразу, первый — завтра.
    assert await enable_daily_stat(db, 1, time(9, 0), msk(10)) == date(2026, 12, 9)
    assert (await db.get_daily_stat(1)).last_date == "2026-12-08"


async def test_change_time_after_todays_report(db):
    await db.set_daily_stat(1, "09:00", "2026-12-08")
    # Сегодня отчёт уже был — новое время начинает действовать завтра.
    assert await enable_daily_stat(db, 1, time(15, 0), msk(10)) == date(2026, 12, 9)
    assert (await db.get_daily_stat(1)).time == "15:00"


# --- Отправка ---


def make_bot(side_effect=None) -> MagicMock:
    return MagicMock(send_message=AsyncMock(side_effect=side_effect))


def sent_to(bot: MagicMock) -> list[int]:
    return [c.args[0] for c in bot.send_message.await_args_list]


async def test_sends_report_to_due_admins(db):
    await db.add_user(500, "buyer")
    await db.set_daily_stat(1, "09:00")
    await db.set_daily_stat(2, "12:00")  # ещё рано
    await db.set_daily_stat(3, "08:00", "2026-12-08")  # сегодня уже получил
    await db.set_daily_stat(4, None)  # выключено
    bot = make_bot()

    await send_daily_reports(bot, db, make_settings(1, 2, 3, 4), msk(9, 0))

    assert sent_to(bot) == [1]
    assert bot.send_message.await_args.args[1].startswith("📊 <b>Статистика бота</b>")
    assert (await db.get_daily_stat(1)).last_date == "2026-12-08"
    assert (await db.get_daily_stat(2)).last_date is None


async def test_sends_once_per_day(db):
    await db.set_daily_stat(1, "09:00")
    bot = make_bot()
    settings = make_settings(1)
    await send_daily_reports(bot, db, settings, msk(9, 0))
    await send_daily_reports(bot, db, settings, msk(9, 30))
    await send_daily_reports(bot, db, settings, msk(23, 59))
    assert sent_to(bot) == [1]
    # На следующий день — снова.
    await send_daily_reports(bot, db, settings, msk(9, 0, day=9))
    assert sent_to(bot) == [1, 1]


async def test_removed_admin_gets_nothing(db):
    await db.set_daily_stat(1, "09:00")
    bot = make_bot()
    await send_daily_reports(bot, db, make_settings(2), msk(10))
    bot.send_message.assert_not_awaited()
    assert (await db.get_daily_stat(1)).time == "09:00"  # настройка осталась


async def test_blocked_admin_does_not_stop_others(db, caplog):
    await db.set_daily_stat(1, "09:00")
    await db.set_daily_stat(2, "09:00")

    def fail_for_first(chat_id, text):
        if chat_id == 1:
            raise TelegramForbiddenError(method=MagicMock(), message="bot was blocked by the user")

    bot = make_bot(fail_for_first)
    await send_daily_reports(bot, db, make_settings(1, 2), msk(9))

    assert sent_to(bot) == [1, 2]
    assert "bot was blocked" in caplog.text
    # Заблокировавшему повторять бесполезно — до завтра не пытаемся.
    assert (await db.get_daily_stat(1)).last_date == "2026-12-08"
    assert (await db.get_daily_stat(2)).last_date == "2026-12-08"


async def test_network_error_retried_later(db):
    await db.set_daily_stat(1, "09:00")
    bot = make_bot(TelegramNetworkError(method=MagicMock(), message="timeout"))
    await send_daily_reports(bot, db, make_settings(1), msk(9))
    assert (await db.get_daily_stat(1)).last_date is None

    bot = make_bot()
    await send_daily_reports(bot, db, make_settings(1), msk(9, 1))
    assert sent_to(bot) == [1]
    assert (await db.get_daily_stat(1)).last_date == "2026-12-08"
