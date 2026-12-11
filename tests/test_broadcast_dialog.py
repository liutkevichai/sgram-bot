"""Диалог /broad и команды /broad_show, /broad_on, /broad_off — через диспетчер со всеми роутерами.

Все запросы бота к Telegram перехватываются и записываются, в сеть ничего не уходит.
"""

from datetime import UTC, datetime
from itertools import count
from unittest.mock import AsyncMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendMessage,
    SendPhoto,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Message,
    MessageEntity,
    PhotoSize,
    Sticker,
    Update,
    User,
)

from bot import texts
from bot.config import Settings
from bot.db import Database
from bot.handlers import get_routers
from bot.tg.keyboards import BroadAction, BroadCallback

ADMIN_ID = 111
SETTINGS = Settings(
    bot_token="123:abc",
    manager_url="https://t.me/manager",
    channel_url="https://t.me/channel",
    pdf_dir=None,
    db_path=None,
    admin_ids=frozenset({ADMIN_ID}),
)
BOT_USER = User(id=123, is_bot=True, first_name="Бот")


class FakeChat:
    """Чат с ботом: отправляет боту сообщения и нажатия, записывает ответы бота."""

    def __init__(self, db: Database, user_id: int = ADMIN_ID) -> None:
        self.dp = Dispatcher(settings=SETTINGS, db=db)
        self.dp.include_routers(*get_routers())
        self.bot = Bot(token="123:abc")
        self.user = User(id=user_id, is_bot=False, first_name="Админ")
        self.calls: list[TelegramMethod] = []
        self._ids = count(1)

    async def _record(self, method: TelegramMethod, *args, **kwargs):
        self.calls.append(method)
        return True

    async def _feed(self, **update) -> list[TelegramMethod]:
        start = len(self.calls)
        with patch.object(Bot, "__call__", AsyncMock(side_effect=self._record)):
            await self.dp.feed_update(self.bot, Update(update_id=next(self._ids), **update))
        return self.calls[start:]

    def _message(self, from_user: User, **fields) -> Message:
        return Message(
            message_id=next(self._ids),
            date=datetime.now(UTC),
            chat=Chat(id=self.user.id, type="private"),
            from_user=from_user,
            **fields,
        )

    async def send(self, text: str | None = None, **fields) -> list[TelegramMethod]:
        if text is not None:
            fields["text"] = text
        return await self._feed(message=self._message(self.user, **fields))

    async def press(self, action: BroadAction, question: str = "вопрос") -> list[TelegramMethod]:
        callback = CallbackQuery(
            id=str(next(self._ids)),
            from_user=self.user,
            chat_instance="chat",
            data=BroadCallback(action=action).pack(),
            message=self._message(BOT_USER, text=question),
        )
        return await self._feed(callback_query=callback)

    def close(self) -> None:
        # Роутеры — общие объекты модулей: отцепляем, чтобы следующий тест собрал диспетчер.
        for router in get_routers():
            router._parent_router = None


def texts_of(calls: list[TelegramMethod]) -> list[str]:
    return [c.text for c in calls if isinstance(c, SendMessage)]


def last_text(calls: list[TelegramMethod]) -> str:
    return texts_of(calls)[-1]


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


@pytest.fixture
def chat(db):
    fake = FakeChat(db)
    yield fake
    fake.close()


async def fill_until_message(chat: FakeChat) -> None:
    await chat.send("/broad")
    await chat.send("12:00")
    await chat.press(BroadAction.YES)
    await chat.send("10")


# --- Полный диалог ---


async def test_full_dialog_saves_broadcast(chat, db):
    await db.add_user(500, "old_buyer", datetime(2026, 1, 1, tzinfo=UTC))

    assert last_text(await chat.send("/broad")) == texts.BROAD_ASK_TIME
    assert last_text(await chat.send("9:30")) == texts.BROAD_ASK_EXCLUDE

    calls = await chat.press(BroadAction.NO, question=texts.BROAD_ASK_EXCLUDE)
    assert any(isinstance(c, AnswerCallbackQuery) for c in calls)  # «часики» убраны
    [edit] = [c for c in calls if isinstance(c, EditMessageText)]
    assert edit.text.endswith(texts.DIALOG_ANSWER.format(answer=texts.NO))
    assert last_text(calls) == texts.BROAD_ASK_DAYS

    assert last_text(await chat.send("7")) == texts.BROAD_ASK_MESSAGE

    calls = await chat.send(
        "Оставьте отзыв 🙏", entities=[MessageEntity(type="bold", offset=0, length=8)]
    )
    preview_header, preview, confirm = calls
    assert preview_header.text.startswith("👀 <b>Предпросмотр</b>")
    assert "<b>09:30</b>" in preview_header.text
    # Сообщение — точно как у пользователей: с оформлением и кнопкой менеджера.
    assert preview.text == "<b>Оставьте</b> отзыв 🙏"
    assert preview.reply_markup.inline_keyboard[0][0].url == SETTINGS.manager_url
    assert confirm.text == texts.BROAD_CONFIRM
    assert await db.get_broadcast() is None  # до «Сохранить» ничего не сохранено

    calls = await chat.press(BroadAction.SAVE, question=texts.BROAD_CONFIRM)
    reply = last_text(calls)
    assert reply.startswith("✅ Регулярная рассылка сохранена и включена.")
    assert "Под условия сейчас подходят пользователей: <b>1</b>" in reply

    setting = await db.get_broadcast()
    assert setting.enabled
    assert (setting.send_time, setting.days, setting.exclude_review_gift) == ("09:30", 7, False)
    assert setting.text_html == "<b>Оставьте</b> отзыв 🙏"
    assert (setting.media_type, setting.media_file_id) == (None, None)
    assert setting.updated_by == ADMIN_ID


async def test_photo_message_and_text_yes_answer(chat, db):
    await chat.send("/broad")
    await chat.send("12:00")
    assert last_text(await chat.send("Да")) == texts.BROAD_ASK_DAYS  # ответ текстом
    await chat.send("10")
    calls = await chat.send(
        photo=[PhotoSize(file_id="PHOTO", file_unique_id="u", width=800, height=800)],
        caption="Подарок 🎁",
    )
    [photo] = [c for c in calls if isinstance(c, SendPhoto)]
    assert (photo.photo, photo.caption) == ("PHOTO", "Подарок 🎁")
    await chat.press(BroadAction.SAVE)
    setting = await db.get_broadcast()
    assert (setting.media_type, setting.media_file_id, setting.text_html) == (
        "photo",
        "PHOTO",
        "Подарок 🎁",
    )
    assert setting.exclude_review_gift


# --- Неверный ввод: объяснение и тот же вопрос ---


@pytest.mark.parametrize("bad", ["25:00", "12.00", "полдень"])
async def test_bad_time_repeats_question(chat, db, bad):
    await chat.send("/broad")
    assert last_text(await chat.send(bad)) == texts.BROAD_BAD_TIME
    assert last_text(await chat.send("12:00")) == texts.BROAD_ASK_EXCLUDE


async def test_bad_exclude_answer(chat):
    await chat.send("/broad")
    await chat.send("12:00")
    assert last_text(await chat.send("может быть")) == texts.BROAD_BAD_EXCLUDE


@pytest.mark.parametrize("bad", ["0", "366", "десять", "1.5"])
async def test_bad_days_repeats_question(chat, bad):
    await chat.send("/broad")
    await chat.send("12:00")
    await chat.press(BroadAction.YES)
    assert last_text(await chat.send(bad)) == texts.BROAD_BAD_DAYS
    assert last_text(await chat.send("365")) == texts.BROAD_ASK_MESSAGE


async def test_sticker_rejected_and_dialog_continues(chat, db):
    await fill_until_message(chat)
    sticker = Sticker(
        file_id="s",
        file_unique_id="s",
        type="regular",
        width=512,
        height=512,
        is_animated=False,
        is_video=False,
    )
    assert last_text(await chat.send(sticker=sticker)) == texts.BROAD_MSG_UNSUPPORTED
    assert last_text(await chat.send("Текст")) == texts.BROAD_CONFIRM


async def test_album_rejected_once(chat):
    await fill_until_message(chat)
    part = dict(photo=[PhotoSize(file_id="p", file_unique_id="p", width=1, height=1)])
    assert last_text(await chat.send(media_group_id="A", **part)) == texts.BROAD_MSG_ALBUM
    assert await chat.send(media_group_id="A", **part) == []  # вторая часть альбома — молча


async def test_long_caption_rejected(chat):
    await fill_until_message(chat)
    calls = await chat.send(
        photo=[PhotoSize(file_id="p", file_unique_id="p", width=1, height=1)], caption="а" * 1025
    )
    assert last_text(calls) == texts.BROAD_MSG_CAPTION_TOO_LONG.format(limit=1024)


async def test_premium_emoji_warning(chat):
    await fill_until_message(chat)
    calls = await chat.send(
        "Скидка 😀",
        entities=[MessageEntity(type="custom_emoji", offset=7, length=2, custom_emoji_id="1")],
    )
    assert last_text(calls).startswith(texts.BROAD_PREMIUM_EMOJI)


async def test_text_in_confirm_step_asks_to_press_button(chat):
    await fill_until_message(chat)
    await chat.send("Текст")
    assert last_text(await chat.send("ну что")) == texts.BROAD_CONFIRM_WAIT


# --- Отмена ---


async def test_cancel_button(chat, db):
    await fill_until_message(chat)
    await chat.send("Текст")
    assert last_text(await chat.press(BroadAction.CANCEL)) == texts.CANCELLED
    assert await db.get_broadcast() is None
    # Диалог закончен: обычное сообщение — снова fallback.
    assert last_text(await chat.send("12:00")) == texts.FALLBACK


async def test_cancel_command(chat, db):
    await chat.send("/broad")
    await chat.send("12:00")
    assert last_text(await chat.send("/cancel")) == texts.CANCELLED
    assert last_text(await chat.send("/cancel")) == texts.NOTHING_TO_CANCEL
    assert await db.get_broadcast() is None


async def test_cancel_keeps_saved_settings(chat, db):
    await fill_until_message(chat)
    await chat.send("Старый текст")
    await chat.press(BroadAction.SAVE)
    await fill_until_message(chat)
    await chat.send("Новый текст")
    await chat.press(BroadAction.CANCEL)
    assert (await db.get_broadcast()).text_html == "Старый текст"


async def test_stale_button_after_restart(chat):
    calls = await chat.press(BroadAction.SAVE)  # диалога нет (бот перезапускался)
    [answer] = [c for c in calls if isinstance(c, AnswerCallbackQuery)]
    assert answer.text == texts.BROAD_STALE
    assert answer.show_alert


async def test_other_commands_work_during_dialog(chat):
    await chat.send("/broad")
    assert last_text(await chat.send("/stat")).startswith("📊 <b>Статистика бота</b>")
    # Диалог продолжается с того же вопроса.
    assert last_text(await chat.send("12:00")) == texts.BROAD_ASK_EXCLUDE


# --- /broad_show, /broad_on, /broad_off ---


async def save_via_dialog(chat: FakeChat, text: str = "Текст рассылки") -> None:
    await fill_until_message(chat)
    await chat.send(text)
    await chat.press(BroadAction.SAVE)


async def test_show_not_configured(chat):
    assert last_text(await chat.send("/broad_show")) == texts.BROAD_NOT_CONFIGURED


async def test_show_settings_and_message(chat):
    await save_via_dialog(chat)
    calls = await chat.send("/broad_show")
    info, message = texts_of(calls)
    assert info.startswith("📬 <b>Регулярная рассылка</b> — " + texts.BROAD_SHOW_ON)
    assert "<b>12:00</b>" in info and "<b>10</b>" in info
    assert "Ближайшая отправка" in info
    assert message == "Текст рассылки"


async def test_off_and_on(chat, db):
    await save_via_dialog(chat)
    assert last_text(await chat.send("/broad_off")) == texts.BROAD_OFF
    assert not (await db.get_broadcast()).enabled
    info = texts_of(await chat.send("/broad_show"))[0]
    assert texts.BROAD_SHOW_OFF in info

    assert last_text(await chat.send("/broad_on")).startswith("✅ Регулярная рассылка включена.")
    setting = await db.get_broadcast()
    assert setting.enabled
    assert setting.text_html == "Текст рассылки"


async def test_on_without_settings_starts_dialog(chat):
    calls = await chat.send("/broad_on")
    assert texts_of(calls) == [texts.BROAD_ON_NOT_CONFIGURED, texts.BROAD_ASK_TIME]
    assert last_text(await chat.send("12:00")) == texts.BROAD_ASK_EXCLUDE


async def test_off_without_settings(chat):
    assert last_text(await chat.send("/broad_off")) == texts.BROAD_OFF_NOT_CONFIGURED


@pytest.mark.parametrize("text", ["/broad later", "/broad show", "/broad once"])
async def test_args_get_hint(chat, text):
    # У /broad нет параметров: старые формы «/broad show» и т. п. получают подсказку.
    assert last_text(await chat.send(text)) == texts.BROAD_BAD_ARGS


async def test_hidden_from_non_admin(db):
    stranger = FakeChat(db, user_id=222)
    try:
        assert last_text(await stranger.send("/broad")) == texts.FALLBACK
        assert last_text(await stranger.send("/broad_show")) == texts.FALLBACK
    finally:
        stranger.close()
