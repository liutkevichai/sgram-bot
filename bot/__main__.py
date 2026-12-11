"""Точка входа: python -m bot"""

import asyncio
import logging
import sys
from contextlib import suppress
from functools import partial

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from bot.config import ConfigError, load_settings
from bot.db import Database
from bot.handlers import get_routers
from bot.services.broadcast import RegularBroadcast
from bot.services.broadcast_once import OnceBroadcast
from bot.services.catalog import CatalogError, load_catalog
from bot.services.daily_stat import send_daily_reports
from bot.services.scheduler import Scheduler
from bot.services.sender import Sender
from bot.tg.commands import setup_commands
from bot.tg.middlewares import SaveUserMiddleware

logger = logging.getLogger(__name__)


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

    sender = Sender(bot, settings.manager_url)
    regular_broadcast = RegularBroadcast(bot, db, sender, settings.admin_ids)
    once_broadcast = OnceBroadcast(bot, db, sender, settings.admin_ids)
    scheduler = Scheduler(
        [
            ("ежедневный отчёт", partial(send_daily_reports, bot, db, settings)),
            ("регулярная рассылка", regular_broadcast.job),
            ("разовая рассылка", once_broadcast.job),
        ],
    )
    scheduler_task: asyncio.Task | None = None
    try:
        await setup_commands(bot, settings.admin_ids)
        me = await bot.get_me()
        scheduler_task = asyncio.create_task(scheduler.run())
        logger.info("Бот @%s запущен (long polling)", me.username)
        await dp.start_polling(bot)
    finally:
        # Сначала останавливаем планировщик и рассылку: им нужны соединение с Telegram и БД.
        if scheduler_task is not None:
            scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler_task
        await regular_broadcast.stop()
        await once_broadcast.stop()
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
