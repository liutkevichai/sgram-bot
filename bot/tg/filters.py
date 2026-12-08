"""Фильтры aiogram."""

from aiogram.filters import Filter
from aiogram.types import CallbackQuery, Message

from bot.config import Settings


class IsAdmin(Filter):
    """Пропускает только админов из ADMIN_IDS, и только в личном чате с ботом."""

    async def __call__(self, event: Message | CallbackQuery, settings: Settings) -> bool:
        user = event.from_user
        if user is None or user.id not in settings.admin_ids:
            return False
        message = event if isinstance(event, Message) else event.message
        return message is None or message.chat.type == "private"
