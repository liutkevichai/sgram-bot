"""Админ-команды. Работают только для админов из ADMIN_IDS.

Для остальных пользователей фильтр роутера не пропускает сообщение, и на него
отвечает fallback, как на любое непонятное сообщение.
"""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message

from bot import texts
from bot.db import Database
from bot.filters import IsAdmin
from bot.stats import build_stat_text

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
