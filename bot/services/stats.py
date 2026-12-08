"""Статистика бота: подсчёты по московским дням и текст сообщения.

Используется командой /stat и (с этапа 8) ежедневным отчётом.
«Рассылки» — только доставленные регулярные рассылки; разовые в статистику не входят.
"""

from datetime import date, datetime, timedelta

from bot import texts
from bot.db import Database
from bot.timeutil import format_date, msk_days_to_utc, today_msk

MONTH_DAYS = 30  # «За 30 дней» — 30 московских дней, включая последний день периода
WEEK_DAYS = 7  # «За 7 дней» — 7 московских дней, включая последний день периода


async def _period(db: Database, last_day: date, days: int, prefix: str) -> dict[str, object]:
    """Подсчёт за `days` московских дней, заканчивая `last_day` включительно.

    Возвращает поля для шаблона: `{prefix}_first`, `{prefix}_last`,
    `{prefix}_users`, `{prefix}_broadcasts`.
    """
    first_day = last_day - timedelta(days=days - 1)
    start, end = msk_days_to_utc(first_day, last_day)
    return {
        f"{prefix}_first": format_date(first_day),
        f"{prefix}_last": format_date(last_day),
        f"{prefix}_users": await db.count_users(start, end),
        f"{prefix}_broadcasts": await db.count_broadcasts(start, end),
    }


async def build_stat_text(db: Database, now: datetime | None = None) -> str:
    """Текст общей статистики: всего, за 30 дней, за 7 дней и за вчера (дни — по Москве)."""
    today = today_msk(now)
    yesterday = today - timedelta(days=1)
    day_start, day_end = msk_days_to_utc(yesterday)

    return texts.STAT.format(
        total_users=await db.count_users(),
        total_broadcasts=await db.count_broadcasts(),
        **await _period(db, today, MONTH_DAYS, "month"),
        **await _period(db, today, WEEK_DAYS, "week"),
        yesterday=format_date(yesterday),
        yesterday_users=await db.count_users(day_start, day_end),
        yesterday_broadcasts=await db.count_broadcasts(day_start, day_end),
    )


async def build_day_stat_text(db: Database, day: date) -> str:
    """Текст статистики на московскую дату `day`.

    Всего — всё до конца `day`; 30 и 7 дней — периоды, заканчивающиеся `day`
    включительно; отдельно — сам день `day`.
    """
    day_start, day_end = msk_days_to_utc(day)
    return texts.STAT_DAY.format(
        date=format_date(day),
        total_users=await db.count_users(end=day_end),
        total_broadcasts=await db.count_broadcasts(end=day_end),
        **await _period(db, day, MONTH_DAYS, "month"),
        **await _period(db, day, WEEK_DAYS, "week"),
        day_users=await db.count_users(day_start, day_end),
        day_broadcasts=await db.count_broadcasts(day_start, day_end),
    )
