from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from aiogram.types import Chat, Message

from bot import texts
from bot.config import Settings
from bot.db import Database
from bot.handlers.menu import on_menu, render_section, show
from bot.services.catalog import Catalog, PdfItem
from bot.tg.keyboards import MenuCallback, PdfCallback, Section, back_kb

SETTINGS = Settings(
    bot_token="123:abc",
    manager_url="https://t.me/manager",
    channel_url="https://t.me/channel",
    pdf_dir=None,
    db_path=None,
    admin_ids=frozenset(),
)
GUIDE = PdfItem(key="g1", button="Гайд", file="guides/a.pdf", message="m")
CATALOG = Catalog(guides=(GUIDE,))


def make_message(text: str | None) -> Message:
    return Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=42, type="private"),
        text=text,
    )


def make_callback(message):
    return SimpleNamespace(
        message=message,
        from_user=SimpleNamespace(id=42),
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


@pytest.mark.parametrize("section", list(Section))
def test_every_section_has_text_and_keyboard(section):
    text, markup = render_section(section, SETTINGS, CATALOG)
    assert text
    assert markup.inline_keyboard


def test_review_gift_text():
    text, _ = render_section(Section.REVIEW_GIFT, SETTINGS, CATALOG)
    assert text == texts.REVIEW_GIFT
    text, _ = render_section(Section.REVIEW_GIFT_SEND, SETTINGS, CATALOG)
    assert text == texts.REVIEW_GIFT_SEND


def test_pdf_section_lists_catalog_items():
    text, markup = render_section(Section.GUIDES, SETTINGS, CATALOG)
    assert text == texts.GUIDES
    first_row = markup.inline_keyboard[0]
    assert first_row[0].text == "Гайд"
    assert PdfCallback.unpack(first_row[0].callback_data).key == "g1"


def test_empty_pdf_section_says_so():
    text, markup = render_section(Section.INSTRUCTIONS, SETTINGS, CATALOG)
    assert text == texts.INSTRUCTIONS + texts.SECTION_EMPTY
    assert len(markup.inline_keyboard) == 1  # только «Назад»


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    await database.add_user(42, "alice")  # строку создаёт SaveUserMiddleware до хендлера
    yield database
    await database.close()


async def review_gift_at(db: Database) -> str | None:
    return (await db.all_users())[0].review_gift_at


async def open_section(db: Database, section: Section) -> None:
    callback = make_callback(make_message("меню"))
    callback.answer = AsyncMock()
    with patch.object(Message, "edit_text", AsyncMock()) as edit:
        await on_menu(callback, MenuCallback(section=section), SETTINGS, CATALOG, db)
    callback.answer.assert_awaited_once()
    edit.assert_awaited_once()


async def test_continue_in_review_gift_marks_user(db):
    await open_section(db, Section.REVIEW_GIFT_SEND)
    first = await review_gift_at(db)
    assert first is not None

    # Повторное нажатие время не меняет.
    await db._conn.execute("UPDATE users SET review_gift_at = '2026-01-01T00:00:00+00:00'")
    await open_section(db, Section.REVIEW_GIFT_SEND)
    assert await review_gift_at(db) == "2026-01-01T00:00:00+00:00"


@pytest.mark.parametrize("section", [s for s in Section if s is not Section.REVIEW_GIFT_SEND])
async def test_other_sections_do_not_mark(db, section):
    await open_section(db, section)
    assert await review_gift_at(db) is None


async def test_review_gift_shown_even_if_db_fails(db):
    await db.close()  # любая операция с закрытой БД падает
    await open_section(db, Section.REVIEW_GIFT_SEND)  # раздел всё равно показан


async def test_show_edits_text_message():
    callback = make_callback(make_message("старое меню"))
    with patch.object(Message, "edit_text", AsyncMock()) as edit:
        await show(callback, "новый текст", back_kb())
    edit.assert_awaited_once()
    callback.bot.send_message.assert_not_awaited()


async def test_show_ignores_not_modified():
    callback = make_callback(make_message("меню"))
    error = TelegramBadRequest(
        method=EditMessageText(text="x"), message="Bad Request: message is not modified"
    )
    with patch.object(Message, "edit_text", AsyncMock(side_effect=error)):
        await show(callback, "меню", back_kb())  # не падает


async def test_show_sends_new_message_when_cannot_edit():
    # Сообщение без текста (например, с PDF) отредактировать через edit_text нельзя.
    callback = make_callback(make_message(None))
    await show(callback, "меню", back_kb())
    callback.bot.send_message.assert_awaited_once()
    assert callback.bot.send_message.await_args.args[:2] == (42, "меню")
