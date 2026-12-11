"""Сообщение рассылки и общий отправитель."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import (
    Animation,
    Chat,
    Document,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    PhotoSize,
    Sticker,
    User,
)

from bot import texts
from bot.services.sender import (
    BroadcastMessage,
    BroadcastMessageError,
    MediaType,
    MessageRejected,
    Sender,
    SendOutcome,
    has_premium_emoji,
    parse_broadcast_message,
    send_broadcast_message,
    utf16_len,
)
from bot.tg.keyboards import broadcast_kb

MANAGER_URL = "https://t.me/manager"


def make_message(**fields) -> Message:
    return Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=1, type="private"),
        from_user=User(id=1, is_bot=False, first_name="Админ"),
        **fields,
    )


def photo(file_id: str, size: int) -> PhotoSize:
    return PhotoSize(file_id=file_id, file_unique_id=file_id, width=size, height=size)


# --- Разбор сообщения админа ---


def test_text_keeps_formatting_and_emoji():
    message = make_message(
        text="Привет 🔥 <друзья> & отзыв",
        entities=[MessageEntity(type="bold", offset=0, length=6)],
    )
    assert parse_broadcast_message(message) == BroadcastMessage(
        "<b>Привет</b> 🔥 &lt;друзья&gt; &amp; отзыв"
    )


def test_photo_with_caption_takes_largest_size():
    message = make_message(
        photo=[photo("small", 90), photo("big", 1280)],
        caption="Подпись",
        caption_entities=[MessageEntity(type="italic", offset=0, length=7)],
    )
    assert parse_broadcast_message(message) == BroadcastMessage(
        "<i>Подпись</i>", MediaType.PHOTO, "big"
    )


def test_photo_without_caption():
    message = make_message(photo=[photo("p", 100)])
    assert parse_broadcast_message(message) == BroadcastMessage("", MediaType.PHOTO, "p")


def test_document_with_caption():
    message = make_message(
        document=Document(file_id="doc", file_unique_id="doc"), caption="Гайд 📖"
    )
    assert parse_broadcast_message(message) == BroadcastMessage(
        "Гайд 📖", MediaType.DOCUMENT, "doc"
    )


def test_sticker_rejected():
    sticker = Sticker(
        file_id="s",
        file_unique_id="s",
        type="regular",
        width=512,
        height=512,
        is_animated=False,
        is_video=False,
    )
    with pytest.raises(MessageRejected) as e:
        parse_broadcast_message(make_message(sticker=sticker))
    assert e.value.reply == texts.BROAD_MSG_UNSUPPORTED


def test_gif_rejected_although_it_is_also_a_document():
    message = make_message(
        animation=Animation(file_id="a", file_unique_id="a", width=1, height=1, duration=1),
        document=Document(file_id="a", file_unique_id="a"),
    )
    with pytest.raises(MessageRejected) as e:
        parse_broadcast_message(message)
    assert e.value.reply == texts.BROAD_MSG_UNSUPPORTED


def test_album_rejected():
    message = make_message(photo=[photo("p", 100)], media_group_id="album1")
    with pytest.raises(MessageRejected) as e:
        parse_broadcast_message(message)
    assert e.value.reply == texts.BROAD_MSG_ALBUM


def test_caption_longer_than_1024_rejected():
    ok = make_message(photo=[photo("p", 100)], caption="а" * 1024)
    assert parse_broadcast_message(ok).media_type is MediaType.PHOTO

    # Эмодзи Telegram считает за 2 символа: 1023 буквы + эмодзи = 1025.
    too_long = make_message(photo=[photo("p", 100)], caption="а" * 1023 + "🔥")
    with pytest.raises(MessageRejected) as e:
        parse_broadcast_message(too_long)
    assert e.value.reply == texts.BROAD_MSG_CAPTION_TOO_LONG.format(limit=1024)


def test_text_longer_than_4096_rejected():
    with pytest.raises(MessageRejected) as e:
        parse_broadcast_message(make_message(text="а" * 4097))
    assert e.value.reply == texts.BROAD_MSG_TEXT_TOO_LONG.format(limit=4096)


def test_utf16_len():
    assert utf16_len("абв") == 3
    assert utf16_len("🔥") == 2


def test_premium_emoji_replaced_by_plain():
    message = make_message(
        text="Скидка 😀!",
        entities=[MessageEntity(type="custom_emoji", offset=7, length=2, custom_emoji_id="42")],
    )
    assert has_premium_emoji(message)
    assert parse_broadcast_message(message).text_html == "Скидка 😀!"


def test_no_premium_emoji():
    assert not has_premium_emoji(make_message(text="просто текст"))


# --- Отправка одного сообщения ---


def make_bot(side_effect=None) -> MagicMock:
    return MagicMock(
        send_message=AsyncMock(side_effect=side_effect),
        send_photo=AsyncMock(side_effect=side_effect),
        send_document=AsyncMock(side_effect=side_effect),
    )


def manager_button(markup: InlineKeyboardMarkup):
    [[button]] = markup.inline_keyboard
    return button.text, button.url


@pytest.mark.parametrize(
    ("message", "method"),
    [
        (BroadcastMessage("Текст"), "send_message"),
        (BroadcastMessage("Подпись", MediaType.PHOTO, "p"), "send_photo"),
        (BroadcastMessage("", MediaType.DOCUMENT, "d"), "send_document"),
        # Из БД тип вложения приходит строкой.
        (BroadcastMessage("", "photo", "p"), "send_photo"),
    ],
)
async def test_send_picks_method_and_adds_keyboard(message, method):
    bot = make_bot()
    await send_broadcast_message(bot, 42, message, broadcast_kb(MANAGER_URL))
    called = getattr(bot, method)
    called.assert_awaited_once()
    for other in {"send_message", "send_photo", "send_document"} - {method}:
        getattr(bot, other).assert_not_awaited()
    args, kwargs = called.await_args
    assert args[0] == 42
    assert manager_button(kwargs["reply_markup"]) == (texts.BTN_BROADCAST_MANAGER, MANAGER_URL)
    if method == "send_message":
        assert args[1] == "Текст"
    else:
        assert args[1] == message.media_file_id
        assert kwargs["caption"] == (message.text_html or None)


@pytest.mark.parametrize(
    ("message", "method"),
    [
        (BroadcastMessage("Текст"), "send_message"),
        (BroadcastMessage("Подпись", MediaType.PHOTO, "p"), "send_photo"),
        (BroadcastMessage("", MediaType.DOCUMENT, "d"), "send_document"),
    ],
)
async def test_send_without_keyboard(message, method):
    bot = make_bot()
    await send_broadcast_message(bot, 42, message)
    _, kwargs = getattr(bot, method).await_args
    assert kwargs["reply_markup"] is None


# --- Отправитель ---


def make_sender(bot) -> tuple[Sender, AsyncMock]:
    sleep = AsyncMock()
    return Sender(bot, sleep=sleep), sleep


async def test_deliver_passes_keyboard():
    bot = make_bot()
    sender, _ = make_sender(bot)
    markup = broadcast_kb(MANAGER_URL)
    await sender.deliver(1, BroadcastMessage("x"), markup)
    assert bot.send_message.await_args.kwargs["reply_markup"] is markup
    await sender.deliver(1, BroadcastMessage("x"))
    assert bot.send_message.await_args.kwargs["reply_markup"] is None


async def test_deliver_success_with_rate_pause():
    bot = make_bot()
    sender, sleep = make_sender(bot)
    assert await sender.deliver(1, BroadcastMessage("x")) is SendOutcome.DELIVERED
    sleep.assert_awaited_once_with(1 / 20)  # не больше 20 сообщений в секунду


async def test_deliver_blocked():
    error = TelegramForbiddenError(method=MagicMock(), message="bot was blocked by the user")
    sender, _ = make_sender(make_bot(error))
    assert await sender.deliver(1, BroadcastMessage("x")) is SendOutcome.BLOCKED


async def test_deliver_waits_on_retry_after_and_continues():
    retry = TelegramRetryAfter(method=MagicMock(), message="Too Many Requests", retry_after=5)
    bot = make_bot([retry, None])
    sender, sleep = make_sender(bot)
    assert await sender.deliver(1, BroadcastMessage("x")) is SendOutcome.DELIVERED
    assert bot.send_message.await_count == 2
    assert sleep.await_args_list[0].args == (5,)


async def test_deliver_gives_up_after_many_retry_after():
    retry = TelegramRetryAfter(method=MagicMock(), message="Too Many Requests", retry_after=1)
    bot = make_bot(retry)
    sender, _ = make_sender(bot)
    assert await sender.deliver(1, BroadcastMessage("x")) is SendOutcome.FAILED
    assert bot.send_message.await_count == 4


async def test_deliver_other_error_is_failed(caplog):
    sender, _ = make_sender(make_bot(TelegramNetworkError(method=MagicMock(), message="timeout")))
    assert await sender.deliver(1, BroadcastMessage("x")) is SendOutcome.FAILED
    assert "не отправлено" in caplog.text


async def test_deliver_chat_not_found_is_failed_not_message_error():
    error = TelegramBadRequest(method=MagicMock(), message="Bad Request: chat not found")
    sender, _ = make_sender(make_bot(error))
    assert await sender.deliver(1, BroadcastMessage("x")) is SendOutcome.FAILED


async def test_deliver_bad_attachment_raises():
    error = TelegramBadRequest(
        method=MagicMock(), message="Bad Request: wrong file identifier/HTTP URL specified"
    )
    sender, _ = make_sender(make_bot(error))
    with pytest.raises(BroadcastMessageError, match="wrong file identifier"):
        await sender.deliver(1, BroadcastMessage("", MediaType.PHOTO, "bad"))
