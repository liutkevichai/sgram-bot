"""Меню команд Telegram (кнопка «Меню» рядом с полем ввода).

Обычные пользователи видят /start и /menu. Каждому админу в его личном чате
дополнительно показываются админ-команды (область видимости «чат админа»).
"""

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from bot import texts

logger = logging.getLogger(__name__)

USER_COMMANDS = [
    BotCommand(command="start", description=texts.CMD_START),
    BotCommand(command="menu", description=texts.CMD_MENU),
]

ADMIN_COMMANDS = [
    *USER_COMMANDS,
    BotCommand(command="admin", description=texts.CMD_ADMIN),
    BotCommand(command="stat", description=texts.CMD_STAT),
    BotCommand(command="csv", description=texts.CMD_CSV),
    BotCommand(command="broad_show", description=texts.CMD_BROAD_SHOW),
    BotCommand(command="broad", description=texts.CMD_BROAD),
    BotCommand(command="broad_once_show", description=texts.CMD_BROAD_ONCE_SHOW),
    BotCommand(command="broad_once", description=texts.CMD_BROAD_ONCE),
]
# Включение/выключение и отмена в меню не попадают, чтобы их не нажали случайно:
# они перечислены в /admin.


async def setup_commands(bot: Bot, admin_ids: frozenset[int]) -> None:
    """Регистрирует меню команд для всех и для каждого админа.

    Если админ ещё ни разу не писал боту, Telegram отвечает «chat not found»:
    пишем предупреждение в лог и продолжаем — остальные админы и сам бот не страдают.
    Меню появится у этого админа после следующего перезапуска бота.
    """
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    for admin_id in sorted(admin_ids):
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except TelegramBadRequest as e:
            logger.warning(
                "Не удалось показать админ-команды админу %s (он ещё не писал боту?): %s",
                admin_id,
                e.message,
            )
