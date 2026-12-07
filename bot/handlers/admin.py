"""Админ-команды. Работают только для админов из ADMIN_IDS.

Для остальных пользователей фильтр роутера не пропускает сообщение, и на него
отвечает fallback, как на любое непонятное сообщение.
"""

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from bot import texts
from bot.db import Database
from bot.export import build_users_csv, csv_file_name
from bot.filters import IsAdmin
from bot.stats import build_day_stat_text, build_stat_text
from bot.timeutil import parse_date, today_msk

router = Router(name="admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    # Этап 8 добавит сюда настройку ежедневного отчёта, этап 9 — состояние аккаунта менеджера.
    await message.answer(texts.ADMIN_HELP)


# Только /stat без параметров; /stat ДД.ММ.ГГГГ и /stat daily — отдельные хендлеры.
@router.message(Command("stat", magic=F.args.is_(None)))
async def cmd_stat(message: Message, db: Database) -> None:
    await message.answer(await build_stat_text(db))


# /stat с параметром, кроме /stat daily … (этап 8): параметр — дата ДД.ММ.ГГГГ.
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
