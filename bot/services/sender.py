"""Отправка рассылок: сообщение рассылки и общий отправитель для регулярной и разовой.

Сообщение рассылки — текст, или картинка с подписью, или файл с подписью (подпись
необязательна). Текст хранится как HTML с оформлением, вложение — только как `file_id`:
Telegram уже хранит файл, бот пересылает его пользователям без повторной загрузки.
Клавиатуру под сообщением выбирает рассылка: у регулярной — кнопка «Написать менеджеру»,
у разовой (объявления) кнопок нет.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, StrEnum

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup, Message

from bot import texts

logger = logging.getLogger(__name__)

# Ограничения Telegram на длину (в символах UTF-16, как считает Telegram).
MAX_TEXT_LENGTH = 4096
MAX_CAPTION_LENGTH = 1024

# Скорость рассылки: лимит Telegram — около 30 сообщений в секунду, держимся ниже.
MESSAGES_PER_SECOND = 20
# Сколько раз ждать по просьбе Telegram («подождите N секунд») на одном пользователе.
MAX_RETRY_AFTER = 3

# Премиум-эмодзи бот отправить не может: оставляем обычный смайлик, который внутри тега.
_CUSTOM_EMOJI_RE = re.compile(r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>', re.DOTALL)

# Ошибки «неверный запрос», которые относятся к получателю, а не к самому сообщению.
_CHAT_ERRORS = ("chat not found", "user not found", "peer_id_invalid", "user is deactivated")


class MediaType(StrEnum):
    PHOTO = "photo"
    DOCUMENT = "document"


@dataclass(frozen=True, slots=True)
class BroadcastMessage:
    """Сообщение рассылки: HTML-текст (подпись) и необязательное вложение."""

    text_html: str
    media_type: MediaType | None = None
    media_file_id: str | None = None


class MessageRejected(Exception):
    """Админ прислал то, что нельзя разослать. `reply` — объяснение для админа."""

    def __init__(self, reply: str) -> None:
        super().__init__(reply)
        self.reply = reply


class BroadcastMessageError(Exception):
    """Telegram не принимает само сообщение рассылки (вложение, разметку): повторять
    на других пользователях бесполезно, рассылку нужно остановить."""


class SendOutcome(Enum):
    DELIVERED = "delivered"
    BLOCKED = "blocked"  # бот заблокирован или аккаунт удалён
    FAILED = "failed"  # прочая ошибка: сеть, сбой Telegram


def utf16_len(text: str) -> int:
    """Длина строки так, как её считает Telegram (эмодзи часто занимают 2 единицы)."""
    return len(text.encode("utf-16-le")) // 2


def has_premium_emoji(message: Message) -> bool:
    entities = message.entities or message.caption_entities or []
    return any(e.type == "custom_emoji" for e in entities)


def parse_broadcast_message(message: Message) -> BroadcastMessage:
    """Сообщение админа → сообщение рассылки. Неподходящее — MessageRejected с объяснением.

    Премиум-эмодзи заменяются обычными: бот не может их отправить.
    """
    if message.media_group_id is not None:
        raise MessageRejected(texts.BROAD_MSG_ALBUM)
    # GIF Telegram присылает и как animation, и как document — это не «файл».
    if message.animation is not None:
        raise MessageRejected(texts.BROAD_MSG_UNSUPPORTED)

    if message.photo:
        media_type, file_id = MediaType.PHOTO, message.photo[-1].file_id  # самый большой размер
    elif message.document is not None:
        media_type, file_id = MediaType.DOCUMENT, message.document.file_id
    elif message.text is not None:
        media_type, file_id = None, None
    else:
        raise MessageRejected(texts.BROAD_MSG_UNSUPPORTED)

    if media_type is None:
        if utf16_len(message.text) > MAX_TEXT_LENGTH:
            raise MessageRejected(texts.BROAD_MSG_TEXT_TOO_LONG.format(limit=MAX_TEXT_LENGTH))
    elif utf16_len(message.caption or "") > MAX_CAPTION_LENGTH:
        raise MessageRejected(texts.BROAD_MSG_CAPTION_TOO_LONG.format(limit=MAX_CAPTION_LENGTH))

    text_html = _CUSTOM_EMOJI_RE.sub(r"\1", message.html_text)
    return BroadcastMessage(text_html, media_type, file_id)


async def send_broadcast_message(
    bot: Bot,
    chat_id: int,
    message: BroadcastMessage,
    markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Отправляет сообщение рассылки одному получателю (и админу при предпросмотре)."""
    caption = message.text_html or None
    match message.media_type:
        case MediaType.PHOTO:
            await bot.send_photo(
                chat_id,
                message.media_file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        case MediaType.DOCUMENT:
            await bot.send_document(
                chat_id,
                message.media_file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        case _:
            await bot.send_message(
                chat_id, message.text_html, parse_mode=ParseMode.HTML, reply_markup=markup
            )


def _is_chat_error(error: TelegramBadRequest) -> bool:
    text = error.message.lower()
    return any(marker in text for marker in _CHAT_ERRORS)


class Sender:
    """Общий отправитель рассылок.

    - не быстрее MESSAGES_PER_SECOND сообщений в секунду;
    - на «подождите N секунд» от Telegram ждёт и пробует снова;
    - `lock` — рассылки идут по очереди: вторая ждёт окончания первой.
    """

    def __init__(
        self,
        bot: Bot,
        rate: float = MESSAGES_PER_SECOND,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.bot = bot
        self.lock = asyncio.Lock()
        self._delay = 1 / rate
        self._sleep = sleep

    async def deliver(
        self,
        chat_id: int,
        message: BroadcastMessage,
        markup: InlineKeyboardMarkup | None = None,
    ) -> SendOutcome:
        """Отправляет сообщение (с клавиатурой `markup`, если она есть) одному пользователю
        и говорит, чем кончилось.

        Ошибка самого сообщения (а не получателя) — BroadcastMessageError.
        """
        outcome = SendOutcome.FAILED
        for _ in range(MAX_RETRY_AFTER + 1):
            try:
                await send_broadcast_message(self.bot, chat_id, message, markup)
            except TelegramRetryAfter as e:
                logger.warning("Рассылка: Telegram просит подождать %s с", e.retry_after)
                await self._sleep(e.retry_after)
                continue
            except TelegramForbiddenError as e:
                logger.info("Рассылка: пользователь %d недоступен: %s", chat_id, e.message)
                outcome = SendOutcome.BLOCKED
            except TelegramBadRequest as e:
                if not _is_chat_error(e):
                    raise BroadcastMessageError(e.message) from e
                logger.warning("Рассылка: пользователю %d не отправлено: %s", chat_id, e.message)
            except Exception:
                logger.exception("Рассылка: пользователю %d не отправлено", chat_id)
            else:
                outcome = SendOutcome.DELIVERED
            break
        else:
            logger.warning(
                "Рассылка: пользователю %d не отправлено, Telegram просит ждать", chat_id
            )
        await self._sleep(self._delay)
        return outcome
