"""Статистика бота: подсчёты по московским дням и текст сообщения.

Используется командой /stat и (с этапа 8) ежедневным отчётом.
«Рассылки» — только доставленные регулярные рассылки; разовые в статистику не входят.
"""

from datetime import date, datetime, timedelta

from bot import texts
from bot.db import Database
from bot.timeutil import format_date, msk_days_to_utc, today_msk

MONTH_DAYS = 30  # «За 30 дней» — 30 московских дней, включая сегодня


async def build_stat_text(db: Database, now: datetime | None = None) -> str:
    """Текст общей статистики: всего, за 30 дней и за вчера (дни — по Москве)."""
    today = today_msk(now)
    month_first = today - timedelta(days=MONTH_DAYS - 1)
    yesterday = today - timedelta(days=1)

    month_start, month_end = msk_days_to_utc(month_first, today)
    day_start, day_end = msk_days_to_utc(yesterday)

    return texts.STAT.format(
        total_users=await db.count_users(),
        total_broadcasts=await db.count_broadcasts(),
        month_first=format_date(month_first),
        month_last=format_date(today),
        month_users=await db.count_users(month_start, month_end),
        month_broadcasts=await db.count_broadcasts(month_start, month_end),
        yesterday=format_date(yesterday),
        yesterday_users=await db.count_users(day_start, day_end),
        yesterday_broadcasts=await db.count_broadcasts(day_start, day_end),
    )


async def build_day_stat_text(db: Database, day: date) -> str:
    """Текст статистики за один московский день."""
    start, end = msk_days_to_utc(day)
    return texts.STAT_DAY.format(
        date=format_date(day),
        users=await db.count_users(start, end),
        broadcasts=await db.count_broadcasts(start, end),
    )
