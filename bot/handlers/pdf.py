"""Выдача PDF по кнопкам гайдов и инструкций."""

import logging

from aiogram import Bot, Router
from aiogram.types import CallbackQuery

from bot import texts
from bot.config import Settings
from bot.db import Database
from bot.services.catalog import Catalog
from bot.services.pdf import PdfUnavailable, send_pdf
from bot.tg.keyboards import PdfCallback, to_main_menu_kb

logger = logging.getLogger(__name__)

router = Router(name="pdf")


@router.callback_query(PdfCallback.filter())
async def on_pdf(
    callback: CallbackQuery,
    callback_data: PdfCallback,
    bot: Bot,
    catalog: Catalog,
    settings: Settings,
    db: Database,
) -> None:
    item = catalog.get(callback_data.key)
    if item is None:
        # Кнопка из старого сообщения, а запись уже убрали из каталога.
        await callback.answer(texts.PDF_OUTDATED, show_alert=True)
        return
    await callback.answer()

    chat_id = callback.from_user.id
    try:
        await send_pdf(bot, chat_id, item, settings.pdf_dir, db, reply_markup=to_main_menu_kb())
        return
    except PdfUnavailable as e:
        logger.error("Не удалось отправить %s: %s", item.file, e)
    except Exception:
        logger.exception("Не удалось отправить %s", item.file)
    # Пользователь не должен остаться без ответа.
    await bot.send_message(chat_id, texts.PDF_UNAVAILABLE, reply_markup=to_main_menu_kb())
