"""Ответ на всё, что бот не понимает: текст, фото, стикеры, неизвестные команды.

Роутер подключается последним, поэтому срабатывает, только если ни один
другой хэндлер не подошёл.
"""

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import Message

from bot import texts
from bot.config import Settings
from bot.tg.keyboards import main_menu_kb

router = Router(name="fallback")


@router.message(F.chat.type == ChatType.PRIVATE)
async def unknown_message(message: Message, settings: Settings) -> None:
    await message.answer(
        texts.FALLBACK, reply_markup=main_menu_kb(settings.manager_url, settings.channel_url)
    )
