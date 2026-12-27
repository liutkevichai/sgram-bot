"""Регулярная рассылка (напоминание об отзыве): кто получает, когда, запуск в фоне.

Каждый день в заданное время (по Москве, с догоном пропущенного в тот же день) рассылка
уходит пользователям, которые:
- ещё не получали регулярную рассылку — каждый получает её один раз за всё время;
- не заблокировали бота;
- пришли в бота N календарных дней назад или раньше (московская дата первого контакта
  + N ≤ сегодня);
- если включено исключение — не нажимали «Продолжить» в разделе «подарок за отзыв».

Каждый получатель отмечается в БД сразу после отправки, поэтому перезапуск посреди
рассылки ничего не дублирует: в тот же день рассылка продолжится с оставшимися.
Отдельного итога админам нет: результат виден в /stat и ежедневном отчёте.
Под сообщением — кнопка «Написать менеджеру».
"""

import asyncio
import html
import logging
from collections import Counter
from contextlib import suppress
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from bot import texts
from bot.db import BroadcastSettings, Database
from bot.services.daily_stat import is_due, next_report_date
from bot.services.sender import BroadcastMessage, BroadcastMessageError, Sender, SendOutcome
from bot.tg.keyboards import broadcast_kb
from bot.timeutil import msk_days_to_utc, now_utc, parse_time, to_msk

logger = logging.getLogger(__name__)

MIN_DAYS = 1
MAX_DAYS = 365
# Сколько получателей читать из БД за раз: условия (например, «есть отметка review_gift_at»)
# перепроверяются на каждой порции, то есть почти в момент отправки.
BATCH_SIZE = 50


def parse_days(text: str) -> int:
    """Число дней от MIN_DAYS до MAX_DAYS. Иначе ValueError."""
    value = text.strip()
    if not value.isdecimal():
        raise ValueError(f"не число: {text!r}")
    days = int(value)
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f"число дней вне диапазона: {days}")
    return days


def first_seen_before(run_date: date, days: int) -> datetime:
    """Граница первого контакта для рассылки в день `run_date` (московский).

    Подходят все, чья московская дата первого контакта ≤ run_date − days, то есть кто
    пришёл раньше начала следующего за ней московского дня. Пример: days = 10,
    рассылка 13.12 → подходят пришедшие до конца 03.12 по Москве.
    """
    return msk_days_to_utc(run_date - timedelta(days=days))[1]


def message_of(setting: BroadcastSettings) -> BroadcastMessage:
    return BroadcastMessage(setting.text_html, setting.media_type, setting.media_file_id)


def _last_run(setting: BroadcastSettings) -> date | None:
    return date.fromisoformat(setting.last_run_date) if setting.last_run_date else None


def next_run_date(setting: BroadcastSettings, now: datetime) -> date:
    """Дата ближайшей рассылки: сегодня, если сегодня её ещё не было, иначе завтра."""
    return next_report_date(_last_run(setting), now)


def started_today_marker(send_time: str, now: datetime) -> str | None:
    """При включении: если время рассылки сегодня уже прошло, первая — завтра.

    Иначе планировщик «догнал» бы её и разослал сразу после включения. Возвращает дату,
    которую нужно считать уже отработанной, или None.
    """
    passed = to_msk(now).time() >= parse_time(send_time)
    return to_msk(now).date().isoformat() if passed else None


async def turn_on(db: Database, now: datetime) -> BroadcastSettings | None:
    """Включает ранее настроенную рассылку. None — рассылка ещё не настраивалась."""
    setting = await db.get_broadcast()
    if setting is None:
        return None
    await db.set_broadcast_enabled(True, started_today_marker(setting.send_time, now))
    return await db.get_broadcast()


async def count_recipients(db: Database, setting: BroadcastSettings, run_date: date) -> int:
    """Сколько пользователей получат рассылку в день `run_date`, если никто не добавится."""
    return await db.count_regular_recipients(
        first_seen_before(run_date, setting.days), setting.exclude_review_gift
    )


async def notify_admins(bot: Bot, admin_ids: frozenset[int], text: str) -> None:
    """Сообщение всем админам. Ошибка у одного — в лог, остальные всё равно получают."""
    for admin_id in sorted(admin_ids):
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            logger.exception("Не удалось отправить уведомление админу %s", admin_id)


async def send_regular(
    db: Database, sender: Sender, run_date: date, markup: InlineKeyboardMarkup
) -> Counter[SendOutcome]:
    """Рассылает регулярную рассылку всем подходящим на `run_date` (с клавиатурой `markup`).
    Возвращает итоги.

    Если рассылку выключили посреди отправки — останавливается. Ошибка самого
    сообщения — BroadcastMessageError.
    """
    result: Counter[SendOutcome] = Counter()
    after_id = 0
    while True:
        setting = await db.get_broadcast()
        if setting is None or not setting.enabled:
            logger.info("Регулярная рассылка выключена во время отправки, остановлена")
            break
        batch = await db.regular_recipients(
            first_seen_before(run_date, setting.days),
            setting.exclude_review_gift,
            after_id,
            BATCH_SIZE,
        )
        if not batch:
            break
        message = message_of(setting)
        for user_id in batch:
            outcome = await sender.deliver(user_id, message, markup)
            result[outcome] += 1
            if outcome is SendOutcome.DELIVERED:
                await db.mark_broadcast_delivered(user_id, now_utc())
            elif outcome is SendOutcome.BLOCKED:
                await db.mark_broadcast_failed(user_id, now_utc())
            after_id = user_id
    return result


class RegularBroadcast:
    """Запускает регулярную рассылку по расписанию. `job` — действие планировщика.

    Сама рассылка идёт отдельной фоновой задачей: планировщик (и ежедневный отчёт)
    не ждёт её окончания, бот всё это время отвечает пользователям.
    """

    def __init__(
        self,
        bot: Bot,
        db: Database,
        sender: Sender,
        admin_ids: frozenset[int],
        manager_url: str,
    ) -> None:
        self._bot = bot
        self._db = db
        self._sender = sender
        self._admin_ids = admin_ids
        self._markup = broadcast_kb(manager_url)
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def job(self, now: datetime) -> None:
        """Пора ли рассылать: включена, время по Москве наступило, сегодня ещё не было."""
        if self.running:
            return
        setting = await self._db.get_broadcast()
        if setting is None or not setting.enabled:
            return
        if not is_due(parse_time(setting.send_time), _last_run(setting), now):
            return
        self._task = asyncio.create_task(self.run(to_msk(now).date()))

    async def run(self, run_date: date) -> None:
        """Одна регулярная рассылка за `run_date`. После неё дата запоминается в БД.

        При остановке бота посреди рассылки дата не запоминается: после перезапуска
        в тот же день рассылка продолжится с теми, кто её ещё не получил.
        """
        async with self._sender.lock:
            logger.info("Регулярная рассылка за %s: начало", run_date)
            try:
                result = await send_regular(self._db, self._sender, run_date, self._markup)
            except BroadcastMessageError as e:
                logger.error("Регулярная рассылка остановлена: Telegram не принял сообщение: %s", e)
                await self._db.set_broadcast_enabled(False)
                await notify_admins(
                    self._bot,
                    self._admin_ids,
                    texts.BROAD_MESSAGE_FAILED.format(error=html.escape(str(e))),
                )
            except Exception:
                logger.exception("Регулярная рассылка за %s прервана ошибкой", run_date)
            else:
                logger.info(
                    "Регулярная рассылка за %s: доставлено %d, недоступны %d, ошибки %d",
                    run_date,
                    result[SendOutcome.DELIVERED],
                    result[SendOutcome.BLOCKED],
                    result[SendOutcome.FAILED],
                )
            # Ошибку тоже считаем запуском: иначе планировщик повторял бы её каждые 30 секунд.
            await self._db.mark_broadcast_run(run_date.isoformat())

    async def stop(self) -> None:
        """Прерывает идущую рассылку (при остановке бота)."""
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
