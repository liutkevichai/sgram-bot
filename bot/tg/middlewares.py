"""Middleware aiogram: код, который выполняется для каждого входящего события."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, User

from bot.db import Database

logger = logging.getLogger(__name__)


class SaveUserMiddleware(BaseMiddleware):
    """Сохраняет пользователя при первом контакте — любом сообщении или нажатии кнопки.

    Если пользователь раньше заблокировал бота (рассылка не дошла), а теперь снова пишет,
    отметка блокировки снимается: рассылки ему снова отправляются.

    Подключается как outer-middleware к `dp.update`, после встроенного
    UserContextMiddleware aiogram, который кладёт автора события в `event_from_user`.
    """

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        if user is not None and not user.is_bot:
            try:
                if await self.db.add_user(user.id, user.username):
                    logger.info("Новый пользователь: %d", user.id)
                elif await self.db.clear_broadcast_failed(user.id):
                    logger.info("Пользователь %d снова пишет боту: рассылки возобновлены", user.id)
            except Exception:
                # Сбой записи в БД не должен мешать пользователю получить ответ.
                logger.exception("Не удалось сохранить пользователя %d", user.id)
        return await handler(event, data)
