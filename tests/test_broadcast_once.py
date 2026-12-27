"""Разовая рассылка: хранение, кто получает, срок, продолжение после перезапуска, итог."""

import asyncio
from datetime import UTC, date, datetime, time
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError

from bot import texts
from bot.db import MIGRATIONS, Database, OnceCounts
from bot.services.broadcast import RegularBroadcast
from bot.services.broadcast_once import OnceBroadcast, send_at_utc, send_once, summary_text
from bot.services.sender import Sender
from bot.timeutil import MSK

MANAGER_URL = "https://t.me/manager"
ADMINS = frozenset({901, 902})


def msk(day: int, hour: int, minute: int = 0) -> datetime:
    """Момент `day`.12.2026 hour:minute по Москве, выраженный в UTC."""
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).astimezone(UTC)


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


async def plan(
    db: Database, send_at: datetime | None = None, *, exclude: bool = False, **extra
) -> bool:
    """Запланировать разовую рассылку (по умолчанию — на 20.12 12:00 по Москве)."""
    return await db.save_once(
        send_at=send_at or msk(20, 12),
        exclude_review_gift=exclude,
        text_html=extra.pop("text_html", "Скидки до пятницы 🔥"),
        media_type=extra.pop("media_type", None),
        media_file_id=extra.pop("media_file_id", None),
        created_by=901,
        now=msk(19, 10),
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
    """Кому ушло сообщение рассылки (без итогов админам)."""
    return [c.args[0] for c in bot.send_message.await_args_list if c.args[0] not in ADMINS]


def admin_reports(bot: MagicMock) -> dict[int, str]:
    return {c.args[0]: c.args[1] for c in bot.send_message.await_args_list if c.args[0] in ADMINS}


async def run_job(job: OnceBroadcast, now: datetime) -> None:
    await job.job(now)
    if job._task is not None:
        await job._task


# --- Хранение ---


async def test_migration_5_creates_table(db):
    assert len(MIGRATIONS) == 5
    assert await db.get_once() is None


def test_send_at_is_moscow_time():
    assert send_at_utc(date(2026, 12, 31), time(12, 0)) == datetime(2026, 12, 31, 9, 0, tzinfo=UTC)


async def test_save_replace_and_cancel(db):
    assert await plan(db, msk(20, 12), text_html="Первая")
    assert await plan(db, msk(21, 15), exclude=True, text_html="Вторая")  # одна — заменяется
    once = await db.get_once()
    assert (once.send_at, once.exclude_review_gift, once.text_html) == (
        "2026-12-21T12:00:00+00:00",
        True,
        "Вторая",
    )
    assert not once.started
    assert once.counts == OnceCounts()
    assert await db.cancel_once()
    assert await db.get_once() is None
    assert not await db.cancel_once()  # отменять уже нечего


async def test_started_cannot_be_replaced_or_cancelled(db):
    await plan(db, msk(20, 12))
    assert await db.start_once(msk(20, 12))
    assert not await plan(db, msk(25, 12), text_html="Новая")
    assert not await db.cancel_once()
    once = await db.get_once()
    assert once.started
    assert once.text_html == "Скидки до пятницы 🔥"


async def test_start_only_when_due(db):
    await plan(db, msk(20, 12))
    assert not await db.start_once(msk(20, 11, 59))
    assert await db.start_once(msk(20, 12))


# --- Кто получает ---


async def test_recipients_and_counts(db):
    for user_id in (1, 2, 3, 4, 5):
        await db.add_user(user_id, None, msk(1, 10))
    await db.mark_broadcast_delivered(1)  # регулярную получал — разовую всё равно получит
    await db.mark_broadcast_failed(2)  # заблокировал бота
    await db.mark_review_gift(3)  # нажал «Продолжить» в разделе подарка

    def fail(chat_id, *args, **kwargs):
        if chat_id == 4:
            raise TelegramForbiddenError(method=MagicMock(), message="bot was blocked by the user")
        if chat_id == 5:
            raise TelegramNetworkError(method=MagicMock(), message="timeout")

    await plan(db, exclude=True)
    assert await db.count_once_recipients(True) == 3
    assert await db.count_once_recipients(False) == 4
    await db.start_once(msk(20, 12))
    bot = make_bot(fail)
    counts = await send_once(db, make_sender(bot))

    assert sent_to(bot) == [1, 4, 5]
    assert counts == OnceCounts(delivered=1, failed=2, excluded=1, skipped_blocked=1)
    users = {u.user_id: u for u in await db.all_users()}
    assert users[4].broadcast_failed_at is not None  # блокировка — отметка
    assert users[5].broadcast_failed_at is None  # сбой сети — без отметки
    # Разовая рассылка не трогает отметки регулярной.
    assert [u.broadcast_sent for u in users.values()] == [1, 0, 0, 0, 0]


async def test_without_exclusion_review_gift_users_receive(db):
    await db.add_user(1, None, msk(1, 10))
    await db.mark_review_gift(1)
    await plan(db, exclude=False)
    await db.start_once(msk(20, 12))
    bot = make_bot()
    counts = await send_once(db, make_sender(bot))
    assert sent_to(bot) == [1]
    assert counts.excluded == 0
    assert bot.send_message.await_args.kwargs["reply_markup"] is None  # объявление без кнопок


# --- По расписанию ---


async def test_job_waits_for_time_then_sends_and_reports(db):
    await db.add_user(1, None, msk(1, 10))
    await db.add_user(2, None, msk(1, 10))
    await db.mark_review_gift(2)
    await plan(db, msk(20, 12), exclude=True)
    bot = make_bot()
    job = OnceBroadcast(bot, db, make_sender(bot), ADMINS)

    await run_job(job, msk(20, 11, 59))
    assert sent_to(bot) == []
    await run_job(job, msk(20, 12))
    assert sent_to(bot) == [1]
    assert await db.get_once() is None  # после отправки строка удалена

    expected = texts.ONCE_SUMMARY.format(
        send_at="20.12.2026 12:00",
        delivered=1,
        failed=0,
        excluded=texts.ONCE_SUMMARY_EXCLUDED.format(count=1),
        skipped=0,
    )
    assert admin_reports(bot) == {901: expected, 902: expected}

    await run_job(job, msk(20, 13))  # второй раз не отправляется
    assert sent_to(bot) == [1]


async def test_past_time_sends_on_next_tick(db):
    await db.add_user(1, None, msk(1, 10))
    await plan(db, msk(1, 12))  # дата уже прошла
    bot = make_bot()
    await run_job(OnceBroadcast(bot, db, make_sender(bot), ADMINS), msk(20, 10))
    assert sent_to(bot) == [1]


async def test_summary_without_exclusion_has_no_excluded_line(db):
    await plan(db, exclude=False)
    once = await db.get_once()
    text = summary_text(once, OnceCounts(delivered=3))
    assert "Исключено" not in text
    assert "Доставлено: <b>3</b>" in text


async def test_report_failure_for_one_admin_does_not_stop_others(db):
    await plan(db, msk(20, 12))

    def admin_901_blocked(chat_id, *args, **kwargs):
        if chat_id == 901:
            raise TelegramForbiddenError(method=MagicMock(), message="bot was blocked by the user")

    bot = make_bot(admin_901_blocked)
    await run_job(OnceBroadcast(bot, db, make_sender(bot), ADMINS), msk(20, 12))
    assert [c.args[0] for c in bot.send_message.await_args_list] == [901, 902]


async def test_restart_in_the_middle_continues_without_repeats(db):
    for user_id in (1, 2, 3):
        await db.add_user(user_id, None, msk(1, 10))
    await plan(db, msk(20, 12))

    # «Бот остановлен» на втором пользователе.
    def stop_on_second(chat_id, *args, **kwargs):
        if chat_id == 2:
            raise asyncio.CancelledError

    bot = make_bot(stop_on_second)
    job = OnceBroadcast(bot, db, make_sender(bot), ADMINS)
    await job.job(msk(20, 12))
    with pytest.raises(asyncio.CancelledError):
        await job._task
    once = await db.get_once()
    assert (once.progress_user_id, once.counts.delivered) == (1, 1)

    # После перезапуска — новый объект, продолжение с того же места.
    bot = make_bot()
    await run_job(OnceBroadcast(bot, db, make_sender(bot), ADMINS), msk(20, 12, 5))
    assert sent_to(bot) == [2, 3]
    assert "Доставлено: <b>3</b>" in admin_reports(bot)[901]  # итог учитывает и первую часть
    assert await db.get_once() is None


async def test_stop_in_the_middle_keeps_broadcast_for_next_start(db):
    """Остановка бота через stop(): рассылка прервана, но не потеряна и не считается законченной."""
    for user_id in (1, 2, 3):
        await db.add_user(user_id, None, msk(1, 10))
    await plan(db, msk(20, 12))
    sending_second = asyncio.Event()

    async def hang_on_second(chat_id, *args, **kwargs):
        if chat_id == 2:
            sending_second.set()
            await asyncio.Event().wait()  # отправка «зависла» до остановки бота

    bot = make_bot(hang_on_second)
    job = OnceBroadcast(bot, db, make_sender(bot), ADMINS)
    await job.job(msk(20, 12))
    async with asyncio.timeout(5):
        await sending_second.wait()
        assert job.running
        await job.stop()

    assert not job.running
    assert admin_reports(bot) == {}  # итога нет: рассылка не закончена
    once = await db.get_once()
    assert (once.progress_user_id, once.counts.delivered) == (1, 1)

    bot = make_bot()
    await run_job(OnceBroadcast(bot, db, make_sender(bot), ADMINS), msk(20, 12, 5))
    assert sent_to(bot) == [2, 3]
    assert await db.get_once() is None


async def test_stop_without_running_broadcast(db):
    bot = make_bot()
    await OnceBroadcast(bot, db, make_sender(bot), ADMINS).stop()
    bot.send_message.assert_not_awaited()


async def test_unexpected_error_stops_and_notifies(db, monkeypatch):
    """Сбой БД посреди рассылки: она снимается, админы узнают, сколько успело уйти."""
    for user_id in (1, 2, 3):
        await db.add_user(user_id, None, msk(1, 10))
    await plan(db, msk(20, 12))
    save_progress = Database.save_once_progress

    async def fail_on_second(self, user_id, counts):
        if user_id == 2:
            raise RuntimeError("диск переполнен")
        await save_progress(self, user_id, counts)

    monkeypatch.setattr(Database, "save_once_progress", fail_on_second)
    bot = make_bot()
    job = OnceBroadcast(bot, db, make_sender(bot), ADMINS)
    await run_job(job, msk(20, 12))

    assert sent_to(bot) == [1, 2]  # третьему уже не отправляли
    expected = texts.ONCE_CRASHED.format(delivered=1)
    assert admin_reports(bot) == {901: expected, 902: expected}
    assert await db.get_once() is None

    await run_job(job, msk(20, 13))  # планировщик не запускает её снова
    assert sent_to(bot) == [1, 2]


async def test_bad_attachment_stops_and_notifies(db):
    for user_id in (1, 2):
        await db.add_user(user_id, None, msk(1, 10))
    await plan(db, media_type="photo", media_file_id="BAD", text_html="")
    bot = make_bot()
    bot.send_photo.side_effect = TelegramBadRequest(
        method=MagicMock(), message="Bad Request: wrong file identifier"
    )
    await run_job(OnceBroadcast(bot, db, make_sender(bot), ADMINS), msk(20, 12))

    assert bot.send_photo.await_count == 1  # на втором пользователе не повторяли
    expected = texts.ONCE_MESSAGE_FAILED.format(
        error="Bad Request: wrong file identifier", delivered=0
    )
    assert admin_reports(bot) == {901: expected, 902: expected}
    assert await db.get_once() is None


async def test_waits_for_regular_broadcast_and_can_be_cancelled_meanwhile(db):
    await db.add_user(1, None, msk(1, 10))
    await db.save_broadcast(
        send_time="12:00",
        days=1,
        exclude_review_gift=False,
        text_html="Регулярная",
        media_type=None,
        media_file_id=None,
        updated_by=901,
    )
    await plan(db, msk(20, 12), text_html="Разовая")
    release = asyncio.Event()

    async def slow_regular(chat_id, text, **kwargs):
        if text == "Регулярная":
            await release.wait()

    bot = make_bot(slow_regular)
    sender = make_sender(bot)
    regular = RegularBroadcast(bot, db, sender, ADMINS, MANAGER_URL)
    once = OnceBroadcast(bot, db, sender, ADMINS)
    await regular.job(msk(20, 12))
    await asyncio.sleep(0)
    await once.job(msk(20, 12))
    await asyncio.sleep(0)

    # Разовая ждёт очереди и ещё не начата — её можно перенести.
    assert not (await db.get_once()).started
    await plan(db, msk(25, 12), text_html="Разовая")
    release.set()
    await regular._task
    await once._task
    texts_sent = [c.args[1] for c in bot.send_message.await_args_list]
    assert texts_sent == ["Регулярная"]  # разовая не ушла: её перенесли на 25-е
    assert (await db.get_once()).send_at == "2026-12-25T09:00:00+00:00"


async def test_regular_and_once_run_in_turn(db):
    await db.add_user(1, None, msk(1, 10))
    await db.save_broadcast(
        send_time="12:00",
        days=1,
        exclude_review_gift=False,
        text_html="Регулярная",
        media_type=None,
        media_file_id=None,
        updated_by=901,
    )
    await plan(db, msk(20, 12), text_html="Разовая")
    order: list[str] = []

    async def record(chat_id, text, **kwargs):
        order.append(text)
        await asyncio.sleep(0)

    bot = make_bot(record)
    sender = make_sender(bot)
    regular = RegularBroadcast(bot, db, sender, ADMINS, MANAGER_URL)
    once = OnceBroadcast(bot, db, sender, ADMINS)
    await regular.job(msk(20, 12))
    await once.job(msk(20, 12))
    await asyncio.gather(regular._task, once._task)
    assert order[:2] == ["Регулярная", "Разовая"]
