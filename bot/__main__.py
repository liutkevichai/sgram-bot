"""Точка входа: python -m bot"""

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from bot import texts
from bot.catalog import CatalogError, load_catalog
from bot.config import ConfigError, load_settings
from bot.db import Database
from bot.handlers import get_routers
from bot.middlewares import SaveUserMiddleware

logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    BotCommand(command="start", description=texts.CMD_START),
    BotCommand(command="menu", description=texts.CMD_MENU),
]


async def main() -> None:
    try:
        settings = load_settings()
    except ConfigError as e:
        logger.critical("Ошибка настроек: %s", e)
        sys.exit(1)

    try:
        catalog = load_catalog(settings.pdf_dir)
    except CatalogError as e:
        logger.critical("Ошибка каталога PDF: %s", e)
        sys.exit(1)
    logger.info(
        "Каталог PDF: гайдов — %d, инструкций — %d",
        len(catalog.guides),
        len(catalog.instructions),
    )

    db = await Database.connect(settings.db_path)
    logger.info("БД открыта: %s", settings.db_path)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # Доступны в хендлерах как аргументы `db: Database`, `settings: Settings`, `catalog: Catalog`.
    dp = Dispatcher(db=db, settings=settings, catalog=catalog)
    dp.update.outer_middleware(SaveUserMiddleware(db))
    dp.include_routers(*get_routers())

    try:
        await bot.set_my_commands(BOT_COMMANDS)
        me = await bot.get_me()
        logger.info("Бот @%s запущен (long polling)", me.username)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await db.close()


def run() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен")


if __name__ == "__main__":
    run()
