"""Регулярная рассылка: кто получает, когда, отметки, ошибки, перезапуск."""

import asyncio
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
)

from bot import texts
from bot.db import Database
from bot.services.broadcast import (
    RegularBroadcast,
    count_recipients,
    first_seen_before,
    next_run_date,
    parse_days,
    send_regular,
    started_today_marker,
    turn_on,
)
from bot.services.sender import Sender, SendOutcome
from bot.services.stats import build_stat_text
from bot.tg.keyboards import broadcast_kb
from bot.timeutil import MSK

MANAGER_URL = "https://t.me/manager"
MARKUP = broadcast_kb(MANAGER_URL)
ADMINS = frozenset({901, 902})


def msk(day: int, hour: int, minute: int = 0) -> datetime:
    """Момент `day`.12.2026 hour:minute по Москве, выраженный в UTC."""
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).astimezone(UTC)


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


async def configure(db: Database, *, days: int = 10, exclude: bool = False, **extra) -> None:
    await db.save_broadcast(
        send_time=extra.pop("send_time", "12:00"),
        days=days,
        exclude_review_gift=exclude,
        text_html=extra.pop("text_html", "Оставьте отзыв 🙏"),
        media_type=extra.pop("media_type", None),
        media_file_id=extra.pop("media_file_id", None),
        updated_by=901,
    )


def make_bot(side_effect=None) -> MagicMock:
    return MagicMock(
        send_message=AsyncMock(side_effect=side_effect),
        send_photo=AsyncMock(side_effect=side_effect),
        send_document=AsyncMock(side_effect=side_effect),
    )


def make_sender(bot) -> Sender:
    return Sender(bot, sleep=AsyncMock())


def sent_to(bot: MagicMock) -> list[int]:
    return [c.args[0] for c in bot.send_message.await_args_list]


async def users(db: Database) -> dict[int, tuple]:
    return {
        u.user_id: (u.broadcast_sent, u.broadcast_at is not None, u.broadcast_failed_at is not None)
        for u in await db.all_users()
    }


# --- Разбор числа дней ---


@pytest.mark.parametrize(("text", "days"), [("1", 1), (" 10 ", 10), ("365", 365)])
def test_parse_days(text, days):
    assert parse_days(text) == days


@pytest.mark.parametrize("text", ["0", "366", "-1", "1.5", "десять", ""])
def test_parse_days_rejects(text):
    with pytest.raises(ValueError):
        parse_days(text)


# --- Кто получает: N календарных дней по Москве ---


def test_first_seen_before_is_end_of_moscow_day():
    # Рассылка 13.12, N = 10 → подходят пришедшие до конца 03.12 по Москве (21:00 UTC).
    assert first_seen_before(date(2026, 12, 13), 10) == datetime(2026, 12, 3, 21, 0, tzinfo=UTC)


async def test_calendar_days_by_moscow(db):
    # Пример из плана: пришёл 3 декабря в 23:00 МСК (20:00 UTC), N = 10 → получит 13 декабря.
    await db.add_user(1, "late_evening", msk(3, 23))
    # 4 декабря в 00:30 МСК (3 декабря 21:30 UTC) — по Москве уже 4-е, получит 14 декабря.
    await db.add_user(2, "early_morning", msk(4, 0, 30))
    await configure(db, days=10)
    setting = await db.get_broadcast()

    assert await count_recipients(db, setting, date(2026, 12, 12)) == 0
    assert await count_recipients(db, setting, date(2026, 12, 13)) == 1
    assert await count_recipients(db, setting, date(2026, 12, 14)) == 2


async def test_recipients_skip_sent_blocked_and_review_gift(db):
    old = msk(1, 10)
    for user_id in (1, 2, 3, 4):
        await db.add_user(user_id, None, old)
    await db.mark_broadcast_delivered(1)  # уже получил
    await db.mark_broadcast_failed(2)  # заблокировал бота
    await db.mark_review_gift(3)  # нажал «Продолжить» в разделе подарка
    cutoff = first_seen_before(date(2026, 12, 20), 10)

    assert await db.regular_recipients(cutoff, False, 0, 100) == [3, 4]
    assert await db.regular_recipients(cutoff, True, 0, 100) == [4]
    assert await db.count_regular_recipients(cutoff, True) == 1
    # Порции по возрастанию id, начиная после указанного.
    assert await db.regular_recipients(cutoff, False, 3, 100) == [4]
    assert await db.regular_recipients(cutoff, False, 0, 1) == [3]


# --- Отправка ---


async def test_send_regular_marks_each_user(db):
    for user_id in (1, 2, 3):
        await db.add_user(user_id, None, msk(1, 10))
    await db.add_user(4, None, msk(19, 10))  # ещё не «созрел»
    await configure(db)

    def fail(chat_id, *args, **kwargs):
        if chat_id == 2:
            raise TelegramForbiddenError(method=MagicMock(), message="bot was blocked by the user")
        if chat_id == 3:
            raise TelegramNetworkError(method=MagicMock(), message="timeout")

    bot = make_bot(fail)
    result = await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)

    assert sent_to(bot) == [1, 2, 3]
    assert result == {SendOutcome.DELIVERED: 1, SendOutcome.BLOCKED: 1, SendOutcome.FAILED: 1}
    assert await users(db) == {
        1: (1, True, False),  # доставлено
        2: (0, False, True),  # заблокировал — отметка
        3: (0, False, False),  # сбой сети — без отметки, попробуем завтра
        4: (0, False, False),
    }

    # На следующий день: 1 уже получил, 2 заблокировал, 3 — повтор.
    bot = make_bot()
    await send_regular(db, make_sender(bot), date(2026, 12, 21), MARKUP)
    assert sent_to(bot) == [3]


async def test_send_regular_with_review_gift_exclusion(db):
    await db.add_user(1, None, msk(1, 10))
    await db.add_user(2, None, msk(1, 10))
    await db.mark_review_gift(2)
    await configure(db, exclude=True)
    bot = make_bot()
    await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)
    assert sent_to(bot) == [1]
    assert bot.send_message.await_args.kwargs["reply_markup"] is MARKUP  # «Написать менеджеру»


async def test_send_regular_without_exclusion_sends_to_review_gift_users(db):
    await db.add_user(1, None, msk(1, 10))
    await db.mark_review_gift(1)
    await configure(db, exclude=False)
    bot = make_bot()
    await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)
    assert sent_to(bot) == [1]


async def test_send_regular_photo(db):
    await db.add_user(1, None, msk(1, 10))
    await configure(db, media_type="photo", media_file_id="PHOTO", text_html="")
    bot = make_bot()
    await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)
    bot.send_photo.assert_awaited_once()
    assert bot.send_photo.await_args.args == (1, "PHOTO")


async def test_restart_in_the_middle_sends_nobody_twice(db):
    for user_id in (1, 2, 3):
        await db.add_user(user_id, None, msk(1, 10))
    await configure(db)

    # «Бот остановлен» на втором пользователе: задача отменяется посреди отправки.
    def stop_on_second(chat_id, *args, **kwargs):
        if chat_id == 2:
            raise asyncio.CancelledError

    bot = make_bot(stop_on_second)
    with pytest.raises(asyncio.CancelledError):
        await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)

    bot = make_bot()
    await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)
    assert sent_to(bot) == [2, 3]  # первому повторно не ушло


async def test_turning_off_stops_sending(db):
    for user_id in range(1, 61):  # больше одной порции
        await db.add_user(user_id, None, msk(1, 10))
    await configure(db)

    async def turn_off_after_first(chat_id, *args, **kwargs):
        if chat_id == 1:
            await db.set_broadcast_enabled(False)

    bot = make_bot(turn_off_after_first)
    await send_regular(db, make_sender(bot), date(2026, 12, 20), MARKUP)
    assert len(sent_to(bot)) == 50  # текущая порция дослана, следующая не начата


async def test_stat_counts_regular_broadcasts(db):
    await db.add_user(1, None, msk(1, 10))
    await configure(db)
    await send_regular(db, make_sender(make_bot()), date(2026, 12, 20), MARKUP)
    text = await build_stat_text(db)
    assert "Отправлено рассылок: 1" in text


# --- По расписанию ---


async def run_job(job: RegularBroadcast, now: datetime) -> None:
    await job.job(now)
    if job._task is not None:
        await job._task


async def test_job_sends_once_per_day_at_time(db):
    await db.add_user(1, None, msk(1, 10))
    await configure(db, send_time="12:00")
    await db.mark_broadcast_run("2026-12-19")
    bot = make_bot()
    job = RegularBroadcast(bot, db, make_sender(bot), ADMINS, MANAGER_URL)

    await run_job(job, msk(20, 11, 59))
    assert sent_to(bot) == []
    await run_job(job, msk(20, 12, 0))
    assert sent_to(bot) == [1]
    assert (await db.get_broadcast()).last_run_date == "2026-12-20"

    # Новый пользователь «созрел», но сегодня рассылка уже была.
    await db.add_user(2, None, msk(2, 10))
    await run_job(job, msk(20, 18, 0))
    assert sent_to(bot) == [1]
    # Догон в тот же день: бот включился в 15:00 следующего дня.
    await run_job(job, msk(21, 15, 0))
    assert sent_to(bot) == [1, 2]
    # Админам отдельного итога нет.
    assert not set(sent_to(bot)) & ADMINS


async def test_job_does_nothing_when_off_or_not_configured(db):
    await db.add_user(1, None, msk(1, 10))
    bot = make_bot()
    job = RegularBroadcast(bot, db, make_sender(bot), ADMINS, MANAGER_URL)
    await run_job(job, msk(20, 12))
    await configure(db)
    await db.set_broadcast_enabled(False)
    await run_job(job, msk(20, 12))
    assert sent_to(bot) == []


async def test_job_does_not_start_twice_while_running(db):
    await db.add_user(1, None, msk(1, 10))
    await configure(db)
    release = asyncio.Event()

    async def slow(*args, **kwargs):
        await release.wait()

    bot = make_bot(slow)
    job = RegularBroadcast(bot, db, make_sender(bot), ADMINS, MANAGER_URL)
    await job.job(msk(20, 12))
    await asyncio.sleep(0)
    first = job._task
    await job.job(msk(20, 12, 1))  # следующий шаг планировщика, рассылка ещё идёт
    assert job._task is first
    release.set()
    await first
    assert sent_to(bot) == [1]


async def test_bad_attachment_stops_disables_and_notifies_admins(db):
    for user_id in (1, 2):
        await db.add_user(user_id, None, msk(1, 10))
    await configure(db, media_type="photo", media_file_id="BAD", text_html="")
    error = TelegramBadRequest(method=MagicMock(), message="Bad Request: wrong file identifier")
    bot = make_bot()
    bot.send_photo.side_effect = error
    job = RegularBroadcast(bot, db, make_sender(bot), ADMINS, MANAGER_URL)

    await run_job(job, msk(20, 12))

    assert bot.send_photo.await_count == 1  # на втором пользователе не повторяли
    assert sorted(sent_to(bot)) == sorted(ADMINS)
    assert bot.send_message.await_args.args[1] == texts.BROAD_MESSAGE_FAILED.format(
        error="Bad Request: wrong file identifier"
    )
    setting = await db.get_broadcast()
    assert not setting.enabled
    assert setting.last_run_date == "2026-12-20"


async def test_stop_cancels_running_broadcast(db):
    await db.add_user(1, None, msk(1, 10))
    await configure(db)

    async def forever(*args, **kwargs):
        await asyncio.Event().wait()

    bot = make_bot(forever)
    job = RegularBroadcast(bot, db, make_sender(bot), ADMINS, MANAGER_URL)
    await job.job(msk(20, 12))
    await asyncio.sleep(0)
    await job.stop()
    assert not job.running
    # Остановили посреди рассылки — дата не запомнена, после перезапуска продолжится.
    assert (await db.get_broadcast()).last_run_date is None


# --- Включение ---


def test_started_today_marker():
    # Включили в 10:00 на 12:00 — первая рассылка сегодня.
    assert started_today_marker("12:00", msk(20, 10)) is None
    # Включили в 13:00 на 12:00 — не «догонять» сразу, первая завтра.
    assert started_today_marker("12:00", msk(20, 13)) == "2026-12-20"


async def test_turn_on(db):
    assert await turn_on(db, msk(20, 13)) is None
    await configure(db, send_time="12:00")
    await db.set_broadcast_enabled(False)
    setting = await turn_on(db, msk(20, 13))
    assert setting.enabled
    assert next_run_date(setting, msk(20, 13)) == date(2026, 12, 21)
