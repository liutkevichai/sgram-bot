"""Отправка PDF с кешированием file_id."""

import logging
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardMarkup
from aiogram.utils.chat_action import ChatActionSender

from bot.db import Database
from bot.services.catalog import MAX_FILE_SIZE, PdfItem

logger = logging.getLogger(__name__)

# Загрузка файла 15–25 МБ может идти дольше стандартного таймаута запроса (60 с).
UPLOAD_TIMEOUT = 300


class PdfUnavailable(Exception):
    """Файл нельзя отправить: его нет на диске, он пустой или слишком большой."""


async def send_pdf(
    bot: Bot,
    chat_id: int,
    item: PdfItem,
    pdf_dir: Path,
    db: Database,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Отправляет PDF подписью `item.message`.

    Если файл уже загружался и с тех пор не менялся (тот же размер и дата изменения),
    отправляет по сохранённому file_id. Иначе загружает с диска и запоминает новый file_id.
    """
    path = pdf_dir / item.file
    try:
        stat = path.stat()
    except OSError as e:
        raise PdfUnavailable(f"файл не найден: {path}") from e
    if stat.st_size == 0:
        raise PdfUnavailable(f"файл пустой: {path}")
    if stat.st_size > MAX_FILE_SIZE:
        raise PdfUnavailable(f"файл больше 50 МБ: {path}")

    cached = await db.get_pdf(item.file)
    if cached and (cached.file_size, cached.file_mtime) == (stat.st_size, stat.st_mtime):
        try:
            await bot.send_document(
                chat_id, cached.file_id, caption=item.message, reply_markup=reply_markup
            )
            return
        except TelegramBadRequest as e:
            # Ошибка в разметке сообщения повторится и при загрузке — не тратим на неё время.
            if "parse entities" in str(e):
                raise
            logger.warning("Telegram не принял file_id для %s (%s), загружаю заново", item.file, e)

    # Пока файл загружается, у пользователя виден статус «отправляет файл...».
    async with ChatActionSender.upload_document(chat_id=chat_id, bot=bot):
        sent = await bot.send_document(
            chat_id,
            FSInputFile(path, filename=path.name),
            caption=item.message,
            reply_markup=reply_markup,
            request_timeout=UPLOAD_TIMEOUT,
        )
    await db.save_pdf(item.file, sent.document.file_id, stat.st_size, stat.st_mtime)
    logger.info("Загружен файл %s", item.file)
