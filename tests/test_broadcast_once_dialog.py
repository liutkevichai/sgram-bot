"""Диалог /broad_once и команды /broad_once_show, /broad_once_cancel.

Через диспетчер со всеми роутерами.
"""

from datetime import UTC, datetime, timedelta

import pytest
from test_broadcast_dialog import ADMIN_ID, FakeChat, last_text, texts_of

from bot import texts
from bot.db import Database
from bot.tg.keyboards import BroadAction
from bot.timeutil import format_date, today_msk

TOMORROW = format_date(today_msk() + timedelta(days=1))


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


async def fill_until_message(chat: FakeChat, day: str = TOMORROW, at: str = "12:00") -> None:
    await chat.send("/broad_once")
    await chat.send(day)
    await chat.send(at)
    await chat.press(BroadAction.NO)


async def plan_via_dialog(chat: FakeChat, text: str = "Разовая рассылка", **kwargs) -> list:
    await fill_until_message(chat, **kwargs)
    await chat.send(text)
    return await chat.press(BroadAction.SAVE)


async def test_full_dialog_plans_broadcast(chat, db):
    await db.add_user(500, None, datetime(2026, 1, 1, tzinfo=UTC))
    reply = last_text(await chat.send("/broad_once"))
    assert reply == texts.ONCE_ASK_DATE.format(example=format_date(today_msk()))
    assert last_text(await chat.send(TOMORROW)) == texts.ONCE_ASK_TIME
    assert last_text(await chat.send("9:30")) == texts.ONCE_ASK_EXCLUDE
    assert last_text(await chat.press(BroadAction.YES)) == texts.ONCE_ASK_MESSAGE

    calls = await chat.send("Скидка 20% 🔥")
    header, preview, confirm = texts_of(calls)
    assert calls[1].reply_markup is None  # объявление — без кнопок
    assert header.startswith("👀 <b>Предпросмотр разовой рассылки</b>")
    assert f"<b>{TOMORROW} 09:30</b>" in header
    assert "подходят пользователей: <b>1</b>" in header
    assert texts.ONCE_PREVIEW_NOW not in header
    assert preview == "Скидка 20% 🔥"
    assert confirm == texts.ONCE_CONFIRM
    assert await db.get_once() is None  # до «Сохранить» ничего не сохранено

    reply = last_text(await chat.press(BroadAction.SAVE))
    assert reply == texts.ONCE_SAVED.format(send_at=f"{TOMORROW} 09:30")
    once = await db.get_once()
    assert once.exclude_review_gift
    assert once.text_html == "Скидка 20% 🔥"
    assert once.created_by == ADMIN_ID
    assert not once.started


async def test_past_date_says_sends_immediately(chat, db):
    await fill_until_message(chat, day="01.01.2026")
    header = texts_of(await chat.send("Текст"))[0]
    assert texts.ONCE_PREVIEW_NOW in header
    assert last_text(await chat.press(BroadAction.SAVE)) == texts.ONCE_SAVED_NOW
    assert await db.get_once() is not None


@pytest.mark.parametrize("bad", ["31.02.2026", "2026-12-31", "завтра", "1.1.2026"])
async def test_bad_date_repeats_question(chat, bad):
    await chat.send("/broad_once")
    assert last_text(await chat.send(bad)) == texts.ONCE_BAD_DATE.format(
        example=format_date(today_msk())
    )
    assert last_text(await chat.send(TOMORROW)) == texts.ONCE_ASK_TIME


async def test_bad_time_repeats_question(chat):
    await chat.send("/broad_once")
    await chat.send(TOMORROW)
    assert last_text(await chat.send("25:00")) == texts.BROAD_BAD_TIME
    assert last_text(await chat.send("12:00")) == texts.ONCE_ASK_EXCLUDE


async def test_cancel_command_and_button(chat, db):
    await chat.send("/broad_once")
    assert last_text(await chat.send("/cancel")) == texts.CANCELLED
    await fill_until_message(chat)
    await chat.send("Текст")
    assert last_text(await chat.press(BroadAction.CANCEL)) == texts.CANCELLED
    assert await db.get_once() is None


# --- Уже запланирована ---


async def test_existing_shown_and_replaced(chat, db):
    await plan_via_dialog(chat, "Старая")
    calls = await chat.send("/broad_once")
    info, message, ask = texts_of(calls)
    assert info.startswith("📣 <b>Разовая рассылка</b> — " + texts.ONCE_SHOW_PLANNED)
    assert message == "Старая"
    assert ask == texts.ONCE_EXISTING_ASK

    assert last_text(await chat.send("что?")) == texts.ONCE_EXISTING_WAIT
    reply = last_text(await chat.press(BroadAction.REPLACE))
    assert reply.startswith("📣 <b>Разовая рассылка</b>")  # вопрос о дате
    await chat.send(TOMORROW)
    await chat.send("18:00")
    await chat.press(BroadAction.NO)
    await chat.send("Новая")
    await chat.press(BroadAction.SAVE)
    assert (await db.get_once()).text_html == "Новая"


async def test_existing_dropped(chat, db):
    await plan_via_dialog(chat)
    await chat.send("/broad_once")
    assert last_text(await chat.press(BroadAction.DROP)) == texts.ONCE_CANCELLED
    assert await db.get_once() is None


async def test_existing_kept(chat, db):
    await plan_via_dialog(chat, "Старая")
    await chat.send("/broad_once")
    assert last_text(await chat.press(BroadAction.CANCEL)) == texts.CANCELLED
    assert (await db.get_once()).text_html == "Старая"


async def test_running_blocks_new_dialog_and_cancel(chat, db):
    await plan_via_dialog(chat, day="01.01.2026")
    await db.start_once(datetime.now(UTC))
    reply = last_text(await chat.send("/broad_once"))
    assert reply == texts.ONCE_RUNNING.format(delivered=0)
    assert last_text(await chat.send("/broad_once_cancel")) == texts.ONCE_CANCEL_RUNNING
    assert (await db.get_once()).started


async def test_save_while_running_is_refused(chat, db):
    await fill_until_message(chat)
    await chat.send("Новая")
    # Пока админ смотрел предпросмотр, началась ранее запланированная рассылка.
    await db.save_once(
        send_at=datetime(2026, 1, 1, tzinfo=UTC),
        exclude_review_gift=False,
        text_html="Идущая",
        media_type=None,
        media_file_id=None,
        created_by=ADMIN_ID,
    )
    await db.start_once(datetime.now(UTC))
    assert last_text(await chat.press(BroadAction.SAVE)) == texts.ONCE_SAVE_RUNNING
    assert (await db.get_once()).text_html == "Идущая"


# --- show / cancel ---


async def test_show_and_cancel(chat, db):
    assert last_text(await chat.send("/broad_once_show")) == texts.ONCE_NONE
    assert last_text(await chat.send("/broad_once_cancel")) == texts.ONCE_NONE
    await plan_via_dialog(chat)
    info, message = texts_of(await chat.send("/broad_once_show"))
    assert f"<b>{TOMORROW} 12:00</b>" in info
    assert message == "Разовая рассылка"
    assert last_text(await chat.send("/broad_once_cancel")) == texts.ONCE_CANCELLED
    assert await db.get_once() is None


async def test_unknown_args(chat):
    assert last_text(await chat.send("/broad_once later")) == texts.ONCE_BAD_ARGS
    # /broad_show — по-прежнему регулярная рассылка.
    assert last_text(await chat.send("/broad_show")) == texts.BROAD_NOT_CONFIGURED


async def test_hidden_from_non_admin(db):
    stranger = FakeChat(db, user_id=222)
    try:
        assert last_text(await stranger.send("/broad_once")) == texts.FALLBACK
        assert last_text(await stranger.send("/broad_once_cancel")) == texts.FALLBACK
    finally:
        stranger.close()
