"""Разовая рассылка: одна запланированная, отправка всем пользователям, итог админам.

Получают все, кроме заблокировавших бота и (если выбрано) нажавших «Продолжить» в разделе «подарок
за отзыв». Получал ли человек регулярную рассылку — неважно, и сама разовая рассылка
на отметки регулярной (`broadcast_sent`) и статистику не влияет. Неудача из-за блокировки
ставит отметку `broadcast_failed_at`, как у регулярной. Это объявление: кнопок под
сообщением нет.

Рассылка хранится в БД до окончания отправки. Пользователи перебираются по возрастанию
`user_id`, после каждого в БД запоминаются прогресс и итоги: если бот перезапустился
посреди рассылки, она продолжится с того же места, без повторов. Пользователь, впервые
пришедший во время рассылки, получит её, только если его id больше уже пройденных.
"""

import asyncio
import html
import logging
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, date, datetime, time

from aiogram import Bot

from bot import texts
from bot.db import Database, OnceCounts, ScheduledBroadcast
from bot.services.broadcast import notify_admins
from bot.services.sender import BroadcastMessage, BroadcastMessageError, Sender, SendOutcome
from bot.timeutil import MSK, format_dt_msk, now_utc, parse_db_time

logger = logging.getLogger(__name__)

# Сколько пользователей читать из БД за раз: «заблокировал» и «есть отметка review_gift_at»
# перепроверяются на каждой порции, то есть почти в момент отправки.
BATCH_SIZE = 50


def send_at_utc(day: date, at: time) -> datetime:
    """Дата и время по Москве, которые ввёл админ, — момент в UTC."""
    return datetime.combine(day, at, tzinfo=MSK).astimezone(UTC)


def message_of(once: ScheduledBroadcast) -> BroadcastMessage:
    return BroadcastMessage(once.text_html, once.media_type, once.media_file_id)


def is_due(once: ScheduledBroadcast, now: datetime) -> bool:
    return parse_db_time(once.send_at) <= now


async def send_once(db: Database, sender: Sender) -> OnceCounts:
    """Отправляет начатую разовую рассылку с места, где она остановилась. Возвращает итоги.

    Ошибка самого сообщения — BroadcastMessageError (итоги на этот момент — в БД).
    """
    once = await db.get_once()
    if once is None or not once.started:
        return OnceCounts()
    message = message_of(once)
    counts = once.counts
    after_id = once.progress_user_id
    while batch := await db.once_candidates(after_id, BATCH_SIZE):
        for user_id, blocked, review_gift in batch:
            after_id = user_id
            if blocked:
                counts = replace(counts, skipped_blocked=counts.skipped_blocked + 1)
                continue
            if review_gift and once.exclude_review_gift:
                counts = replace(counts, excluded=counts.excluded + 1)
                continue
            outcome = await sender.deliver(user_id, message)
            if outcome is SendOutcome.DELIVERED:
                counts = replace(counts, delivered=counts.delivered + 1)
            else:
                counts = replace(counts, failed=counts.failed + 1)
                if outcome is SendOutcome.BLOCKED:
                    await db.mark_broadcast_failed(user_id, now_utc())
            await db.save_once_progress(user_id, counts)
        # Пропущенные без отправки — одним сохранением на порцию.
        await db.save_once_progress(after_id, counts)
    return counts


def summary_text(once: ScheduledBroadcast, counts: OnceCounts) -> str:
    excluded = ""
    if once.exclude_review_gift:
        excluded = texts.ONCE_SUMMARY_EXCLUDED.format(count=counts.excluded)
    return texts.ONCE_SUMMARY.format(
        send_at=format_dt_msk(parse_db_time(once.send_at)),
        delivered=counts.delivered,
        failed=counts.failed,
        excluded=excluded,
        skipped=counts.skipped_blocked,
    )


class OnceBroadcast:
    """Запускает разовую рассылку, когда наступило её время. `job` — действие планировщика.

    Рассылка идёт отдельной фоновой задачей, бот всё это время отвечает пользователям.
    Если в это время идёт регулярная рассылка, разовая ждёт её окончания (`sender.lock`);
    пока ждёт, её ещё можно отменить или заменить.
    """

    def __init__(self, bot: Bot, db: Database, sender: Sender, admin_ids: frozenset[int]) -> None:
        self._bot = bot
        self._db = db
        self._sender = sender
        self._admin_ids = admin_ids
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def job(self, now: datetime) -> None:
        """Пора ли: рассылка есть и её время наступило (или она прервана перезапуском)."""
        if self.running:
            return
        once = await self._db.get_once()
        if once is None or not is_due(once, now):
            return
        self._task = asyncio.create_task(self.run(now))

    async def run(self, now: datetime) -> None:
        """Отправляет рассылку, время которой наступило к моменту `now`, и сообщает итог."""
        async with self._sender.lock:
            # Пока ждали очереди, рассылку могли отменить или перенести на потом.
            if not await self._db.start_once(now):
                return
            once = await self._db.get_once()
            logger.info("Разовая рассылка на %s: начало (или продолжение)", once.send_at)
            try:
                counts = await send_once(self._db, self._sender)
            except BroadcastMessageError as e:
                logger.error("Разовая рассылка остановлена: Telegram не принял сообщение: %s", e)
                await self._finish(
                    texts.ONCE_MESSAGE_FAILED.format(
                        error=html.escape(str(e)), delivered=await self._delivered()
                    )
                )
            except Exception:
                logger.exception("Разовая рассылка прервана ошибкой")
                await self._finish(texts.ONCE_CRASHED.format(delivered=await self._delivered()))
            else:
                logger.info(
                    "Разовая рассылка: доставлено %d, не удалось %d, исключено %d, "
                    "пропущено (блокировка) %d",
                    counts.delivered,
                    counts.failed,
                    counts.excluded,
                    counts.skipped_blocked,
                )
                await self._finish(summary_text(once, counts))

    async def _delivered(self) -> int:
        once = await self._db.get_once()
        return once.counts.delivered if once else 0

    async def _finish(self, report: str) -> None:
        """Удаляет рассылку из БД и сообщает итог всем админам."""
        try:
            await self._db.finish_once()
        except Exception:
            logger.exception("Разовая рассылка: не удалось удалить её из БД")
        await notify_admins(self._bot, self._admin_ids, report)

    async def stop(self) -> None:
        """Прерывает идущую рассылку (при остановке бота). Продолжится после перезапуска."""
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
