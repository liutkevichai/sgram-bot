"""Админ-команды. Работают только для админов из ADMIN_IDS.

Для остальных пользователей фильтр роутера не пропускает сообщение, и на него
отвечает fallback, как на любое непонятное сообщение.
"""

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, Message

from bot import texts
from bot.db import Database, ScheduledBroadcast
from bot.services.daily_stat import enable_daily_stat, parse_daily_args
from bot.services.export import build_users_csv, csv_file_name
from bot.services.stats import build_day_stat_text, build_stat_text
from bot.tg.filters import IsAdmin
from bot.timeutil import (
    format_date,
    format_dt_msk,
    format_time,
    now_utc,
    parse_date,
    parse_db_time,
    today_msk,
)

router = Router(name="admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


def once_status_line(once: ScheduledBroadcast | None) -> str:
    """Строка о разовой рассылке для /admin."""
    if once is None:
        return texts.ONCE_STATUS_LINE_NONE
    if once.started:
        return texts.ONCE_STATUS_LINE_RUNNING
    return texts.ONCE_STATUS_LINE_PLANNED.format(send_at=format_dt_msk(parse_db_time(once.send_at)))


@router.message(Command("admin"))
async def cmd_admin(message: Message, db: Database) -> None:
    setting = await db.get_daily_stat(message.from_user.id)
    if setting and setting.time:
        daily = texts.DAILY_STATUS_ON.format(time=setting.time)
    else:
        daily = texts.DAILY_STATUS_OFF
    broadcast = await db.get_broadcast()
    if broadcast is None:
        broad = texts.BROAD_STATUS_LINE_NONE
    elif broadcast.enabled:
        broad = texts.BROAD_STATUS_LINE_ON.format(time=broadcast.send_time, days=broadcast.days)
    else:
        broad = texts.BROAD_STATUS_LINE_OFF
    once = once_status_line(await db.get_once())
    await message.answer(texts.ADMIN_HELP.format(daily=daily, broad=broad, once=once))


# Прерывает любой диалог настройки (рассылки). Работает в любом состоянии диалога.
@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    if await state.get_state() is None:
        await message.answer(texts.NOTHING_TO_CANCEL)
        return
    await state.clear()
    await message.answer(texts.CANCELLED)


# Только /stat без параметров; /stat ДД.ММ.ГГГГ и /stat daily — отдельные хендлеры.
@router.message(Command("stat", magic=F.args.is_(None)))
async def cmd_stat(message: Message, db: Database) -> None:
    await message.answer(await build_stat_text(db))


# /stat daily, /stat daily ЧЧ:ММ, /stat daily off — ежедневный отчёт этому админу.
@router.message(Command("stat", magic=F.args.lower().startswith("daily")))
async def cmd_stat_daily(message: Message, command: CommandObject, db: Database) -> None:
    try:
        report_time = parse_daily_args(command.args)
    except ValueError:
        await message.answer(texts.DAILY_BAD_ARGS)
        return

    admin_id = message.from_user.id
    if report_time is None:
        await db.set_daily_stat(admin_id, None)
        await message.answer(texts.DAILY_OFF)
        return

    now = now_utc()
    next_date = await enable_daily_stat(db, admin_id, report_time, now)
    day = texts.DAILY_TODAY if next_date == today_msk(now) else texts.DAILY_TOMORROW
    await message.answer(
        texts.DAILY_ON.format(time=format_time(report_time), day=day, date=format_date(next_date))
    )


# /stat с параметром, кроме /stat daily …: параметр — дата ДД.ММ.ГГГГ.
@router.message(Command("stat", magic=F.args & ~F.args.lower().startswith("daily")))
async def cmd_stat_day(message: Message, command: CommandObject, db: Database) -> None:
    try:
        day = parse_date(command.args)
    except ValueError:
        await message.answer(texts.STAT_BAD_DATE)
        return
    await message.answer(await build_day_stat_text(db, day))


@router.message(Command("csv"))
async def cmd_csv(message: Message, db: Database) -> None:
    users = await db.all_users()
    await message.answer_document(
        BufferedInputFile(build_users_csv(users), filename=csv_file_name(today_msk())),
        caption=texts.CSV_CAPTION.format(count=len(users)),
    )
