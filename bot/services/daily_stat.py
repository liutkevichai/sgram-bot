"""Ежедневный отчёт `/stat daily`: разбор команды, «пора ли отправлять», отправка.

Каждый админ сам выбирает время (по Москве). Отчёт — то же сообщение, что у /stat.
Пропущенный отчёт догоняется в тот же день (бот был выключен в 09:00 и включился
в 09:20 — отчёт придёт в 09:20); за прошлые дни не досылается.
"""

import logging
from datetime import date, datetime, time, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from bot.config import Settings
from bot.db import Database
from bot.services.stats import build_stat_text
from bot.timeutil import format_time, parse_time, to_msk

logger = logging.getLogger(__name__)

DEFAULT_TIME = time(9, 0)


def parse_daily_args(args: str) -> time | None:
    """Параметры `/stat daily [ЧЧ:ММ|off]` → время отчёта; None — выключить.

    `daily` — 09:00; `daily 7:30` — 07:30; `daily off` — None. Иначе ValueError.
    """
    words = args.split()
    if not words or words[0].lower() != "daily" or len(words) > 2:
        raise ValueError(f"неверные параметры /stat daily: {args!r}")
    if len(words) == 1:
        return DEFAULT_TIME
    if words[1].lower() == "off":
        return None
    return parse_time(words[1])


def is_due(report_time: time, last_date: date | None, now: datetime) -> bool:
    """Пора ли отправить отчёт: время по Москве наступило, а сегодня отчёта ещё не было."""
    now_msk = to_msk(now)
    return last_date != now_msk.date() and now_msk.time() >= report_time


def next_report_date(last_date: date | None, now: datetime) -> date:
    """Дата ближайшего отчёта: сегодня, если сегодня его ещё не было, иначе завтра."""
    today = to_msk(now).date()
    return today if last_date != today else today + timedelta(days=1)


async def enable_daily_stat(db: Database, admin_id: int, report_time: time, now: datetime) -> date:
    """Включает отчёт (или меняет время). Возвращает дату ближайшего отчёта.

    Если выбранное время сегодня уже прошло, первый отчёт придёт завтра: иначе
    планировщик «догнал» бы его и прислал сразу после команды.
    """
    today = to_msk(now).date()
    passed = to_msk(now).time() >= report_time
    await db.set_daily_stat(
        admin_id, format_time(report_time), today.isoformat() if passed else None
    )
    setting = await db.get_daily_stat(admin_id)
    last_date = date.fromisoformat(setting.last_date) if setting.last_date else None
    return next_report_date(last_date, now)


async def send_daily_reports(bot: Bot, db: Database, settings: Settings, now: datetime) -> None:
    """Отправляет отчёт всем админам, кому пора. Вызывается планировщиком.

    - Админ, удалённый из ADMIN_IDS, отчёт не получает (настройка остаётся в БД).
    - Админ заблокировал бота или чат не найден — в лог, отчёт за сегодня считается
      отправленным (повторять бесполезно).
    - Прочие ошибки (сеть, сбой Telegram) — в лог, попытка повторится на следующем шаге
      планировщика.
    - Ошибка у одного админа не мешает остальным.
    """
    today = to_msk(now).date()
    due = [
        s
        for s in await db.daily_stat_subscribers()
        if s.admin_id in settings.admin_ids
        and is_due(
            parse_time(s.time),
            date.fromisoformat(s.last_date) if s.last_date else None,
            now,
        )
    ]
    if not due:
        return

    text = await build_stat_text(db, now)
    for setting in due:
        try:
            await bot.send_message(setting.admin_id, text)
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            logger.warning(
                "Ежедневный отчёт админу %s не доставлен, до завтра не повторяем: %s",
                setting.admin_id,
                e.message,
            )
        except Exception:
            logger.exception(
                "Ежедневный отчёт админу %s не отправлен, повторим позже", setting.admin_id
            )
            continue
        await db.mark_daily_stat_sent(setting.admin_id, today.isoformat())
