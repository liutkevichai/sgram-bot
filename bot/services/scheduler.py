"""Планировщик: одна фоновая задача asyncio, которая раз в 30 секунд проверяет,
не пора ли что-то сделать (ежедневный отчёт, позже — рассылки и проверка аккаунта менеджера).

Каждое действие само решает, пора ли ему, и само запоминает в БД, когда выполнялось,
поэтому не повторяется дважды. Ошибка в одном действии пишется в лог и не останавливает
ни остальные действия, ни планировщик, ни бота.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

from bot.timeutil import now_utc

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 30.0

# Действие планировщика: получает текущее время (UTC) и само решает, пора ли ему.
Job = Callable[[datetime], Awaitable[None]]


class Scheduler:
    def __init__(self, jobs: Sequence[tuple[str, Job]], interval: float = INTERVAL_SECONDS) -> None:
        self._jobs = list(jobs)
        self._interval = interval

    async def tick(self, now: datetime | None = None) -> None:
        """Один шаг: по очереди запускает все действия."""
        now = now or now_utc()
        for name, job in self._jobs:
            try:
                await job(now)
            except Exception:
                logger.exception("Планировщик: ошибка в действии «%s»", name)

    async def run(self) -> None:
        """Работает, пока задачу не отменят (при остановке бота)."""
        logger.info("Планировщик запущен, проверка раз в %g с", self._interval)
        while True:
            await self.tick()
            await asyncio.sleep(self._interval)
