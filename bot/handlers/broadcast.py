"""Регулярная рассылка: диалог настройки /broad и команды /broad_show, /broad_on, /broad_off.

Диалог — машина состояний aiogram (хранится в памяти): время → исключать ли нажавших
«Продолжить» в разделе подарка → число дней → сообщение → предпросмотр и «Сохранить» / «Отмена».
При неверном вводе бот объясняет ошибку и ждёт ответ на тот же вопрос. Прервать —
/cancel (в handlers/admin.py) или кнопкой «Отмена». Только для админов.
"""

import html
import logging
from contextlib import suppress
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import texts
from bot.config import Settings
from bot.db import BroadcastSettings, Database
from bot.services.broadcast import (
    count_recipients,
    next_run_date,
    parse_days,
    started_today_marker,
    turn_on,
)
from bot.services.sender import (
    BroadcastMessage,
    MediaType,
    MessageRejected,
    has_premium_emoji,
    parse_broadcast_message,
    send_broadcast_message,
)
from bot.tg.filters import IsAdmin
from bot.tg.keyboards import (
    BroadAction,
    BroadCallback,
    broad_cancel_kb,
    broad_confirm_kb,
    broad_yes_no_kb,
    broadcast_kb,
)
from bot.timeutil import (
    format_date,
    format_dt_msk,
    format_time,
    now_utc,
    parse_db_time,
    parse_time,
    today_msk,
)

logger = logging.getLogger(__name__)

router = Router(name="broadcast")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


class BroadSetup(StatesGroup):
    time = State()
    exclude = State()
    days = State()
    message = State()
    confirm = State()


def describe(send_time: str, days: int, exclude: bool) -> str:
    return texts.BROAD_SETTINGS.format(
        time=send_time, days=days, exclude=texts.YES if exclude else texts.NO
    )


async def next_run_text(db: Database, setting: BroadcastSettings, now: datetime) -> str:
    """Когда ближайшая рассылка и сколько пользователей под неё сейчас подходит."""
    run_date = next_run_date(setting, now)
    day = texts.DAILY_TODAY if run_date == today_msk(now) else texts.DAILY_TOMORROW
    return texts.BROAD_NEXT.format(
        day=day,
        date=format_date(run_date),
        time=setting.send_time,
        count=await count_recipients(db, setting, run_date),
    )


async def close_question(callback: CallbackQuery, answer: str) -> None:
    """Убирает кнопки с вопроса и дописывает выбранный ответ."""
    message = callback.message
    if not isinstance(message, Message) or message.text is None:
        return
    with suppress(TelegramBadRequest):
        await message.edit_text(
            message.html_text + texts.DIALOG_ANSWER.format(answer=answer), reply_markup=None
        )


# --- Команды ---


async def start_setup(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(BroadSetup.time)
    await message.answer(texts.BROAD_ASK_TIME, reply_markup=broad_cancel_kb())


@router.message(Command("broad", magic=F.args.is_(None)))
async def cmd_broad(message: Message, state: FSMContext) -> None:
    await start_setup(message, state)


# /broad с параметром — подсказка со списком команд (например, старое «/broad show»).
@router.message(Command("broad", magic=F.args))
async def cmd_broad_args(message: Message) -> None:
    await message.answer(texts.BROAD_BAD_ARGS)


@router.message(Command("broad_on"))
async def cmd_broad_on(message: Message, state: FSMContext, db: Database) -> None:
    now = now_utc()
    setting = await turn_on(db, now)
    if setting is None:
        await message.answer(texts.BROAD_ON_NOT_CONFIGURED)
        await start_setup(message, state)
        return
    await message.answer(texts.BROAD_ON.format(next=await next_run_text(db, setting, now)))


@router.message(Command("broad_off"))
async def cmd_broad_off(message: Message, db: Database) -> None:
    if await db.set_broadcast_enabled(False):
        await message.answer(texts.BROAD_OFF)
    else:
        await message.answer(texts.BROAD_OFF_NOT_CONFIGURED)


@router.message(Command("broad_show"))
async def show_broadcast(message: Message, db: Database, settings: Settings) -> None:
    setting = await db.get_broadcast()
    if setting is None:
        await message.answer(texts.BROAD_NOT_CONFIGURED)
        return
    next_text = ""
    if setting.enabled:
        next_text = "\n\n" + await next_run_text(db, setting, now_utc())
    await message.answer(
        texts.BROAD_SHOW.format(
            status=texts.BROAD_SHOW_ON if setting.enabled else texts.BROAD_SHOW_OFF,
            settings=describe(setting.send_time, setting.days, setting.exclude_review_gift),
            updated_at=format_dt_msk(parse_db_time(setting.updated_at)),
            updated_by=setting.updated_by,
            next=next_text,
        )
    )
    broadcast = BroadcastMessage(setting.text_html, setting.media_type, setting.media_file_id)
    await send_preview(message.bot, message.chat.id, broadcast, broadcast_kb(settings.manager_url))


async def send_preview(
    bot: Bot, chat_id: int, broadcast: BroadcastMessage, markup: InlineKeyboardMarkup | None
) -> bool:
    """Сообщение рассылки админу — точно как его увидят пользователи, с той же клавиатурой
    `markup`. False — не вышло."""
    try:
        await send_broadcast_message(bot, chat_id, broadcast, markup)
    except TelegramBadRequest as e:
        logger.warning("Предпросмотр рассылки не отправлен: %s", e.message)
        await bot.send_message(
            chat_id, texts.BROAD_PREVIEW_FAILED.format(error=html.escape(e.message))
        )
        return False
    return True


# --- Шаги диалога ---


@router.message(BroadSetup.time)
async def step_time(message: Message, state: FSMContext) -> None:
    try:
        send_time = parse_time(message.text or "")
    except ValueError:
        await message.answer(texts.BROAD_BAD_TIME, reply_markup=broad_cancel_kb())
        return
    await state.update_data(time=format_time(send_time))
    await state.set_state(BroadSetup.exclude)
    await message.answer(texts.BROAD_ASK_EXCLUDE, reply_markup=broad_yes_no_kb())


async def set_exclude(bot: Bot, chat_id: int, state: FSMContext, exclude: bool) -> None:
    await state.update_data(exclude=exclude)
    await state.set_state(BroadSetup.days)
    await bot.send_message(chat_id, texts.BROAD_ASK_DAYS, reply_markup=broad_cancel_kb())


@router.callback_query(
    BroadSetup.exclude, BroadCallback.filter(F.action.in_({BroadAction.YES, BroadAction.NO}))
)
async def step_exclude_button(
    callback: CallbackQuery, callback_data: BroadCallback, state: FSMContext
) -> None:
    await callback.answer()
    exclude = callback_data.action is BroadAction.YES
    await close_question(callback, texts.YES if exclude else texts.NO)
    await set_exclude(callback.bot, callback.from_user.id, state, exclude)


@router.message(BroadSetup.exclude)
async def step_exclude_text(message: Message, state: FSMContext) -> None:
    answer = (message.text or "").strip().lower()
    if answer not in (texts.ANSWER_YES, texts.ANSWER_NO):
        await message.answer(texts.BROAD_BAD_EXCLUDE, reply_markup=broad_yes_no_kb())
        return
    await set_exclude(message.bot, message.chat.id, state, answer == texts.ANSWER_YES)


@router.message(BroadSetup.days)
async def step_days(message: Message, state: FSMContext) -> None:
    try:
        days = parse_days(message.text or "")
    except ValueError:
        await message.answer(texts.BROAD_BAD_DAYS, reply_markup=broad_cancel_kb())
        return
    await state.update_data(days=days)
    await state.set_state(BroadSetup.message)
    await message.answer(texts.BROAD_ASK_MESSAGE, reply_markup=broad_cancel_kb())


async def receive_message(message: Message, state: FSMContext) -> BroadcastMessage | None:
    """Шаг «сообщение рассылки» (общий для /broad и /broad_once).

    Неподходящее сообщение — объяснение админу и None: ждём другое на том же шаге.
    """
    data = await state.get_data()
    album = message.media_group_id
    if album is not None and album == data.get("rejected_album"):
        return None  # остальные части уже отклонённого альбома — без повторной подсказки
    try:
        return parse_broadcast_message(message)
    except MessageRejected as e:
        if album is not None:
            await state.update_data(rejected_album=album)
        await message.answer(e.reply, reply_markup=broad_cancel_kb())
        return None


async def preview_and_confirm(
    message: Message,
    state: FSMContext,
    broadcast: BroadcastMessage,
    markup: InlineKeyboardMarkup | None,
    header: str,
    confirm: str,
    confirm_state: State,
) -> None:
    """Предпросмотр (заголовок, затем сообщение как у пользователей) и «Сохранить»/«Отмена»."""
    await message.answer(header)
    if not await send_preview(message.bot, message.chat.id, broadcast, markup):
        return  # ждём другое сообщение на том же шаге
    await state.update_data(
        text_html=broadcast.text_html,
        media_type=broadcast.media_type,
        media_file_id=broadcast.media_file_id,
    )
    await state.set_state(confirm_state)
    if has_premium_emoji(message):
        confirm = texts.BROAD_PREMIUM_EMOJI + "\n\n" + confirm
    await message.answer(confirm, reply_markup=broad_confirm_kb())


@router.message(BroadSetup.message)
async def step_message(message: Message, state: FSMContext, settings: Settings) -> None:
    broadcast = await receive_message(message, state)
    if broadcast is None:
        return
    data = await state.get_data()
    await preview_and_confirm(
        message,
        state,
        broadcast,
        broadcast_kb(settings.manager_url),
        texts.BROAD_PREVIEW.format(settings=describe(data["time"], data["days"], data["exclude"])),
        texts.BROAD_CONFIRM,
        BroadSetup.confirm,
    )


@router.message(BroadSetup.confirm)
async def step_confirm_text(message: Message) -> None:
    await message.answer(texts.BROAD_CONFIRM_WAIT)


@router.callback_query(BroadSetup.confirm, BroadCallback.filter(F.action == BroadAction.SAVE))
async def step_save(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await callback.answer()
    data = await state.get_data()
    await state.clear()
    now = now_utc()
    media_type = data["media_type"]
    await db.save_broadcast(
        send_time=data["time"],
        days=data["days"],
        exclude_review_gift=data["exclude"],
        text_html=data["text_html"],
        media_type=MediaType(media_type) if media_type else None,
        media_file_id=data["media_file_id"],
        updated_by=callback.from_user.id,
        run_date=started_today_marker(data["time"], now),
        now=now,
    )
    logger.info("Админ %d сохранил регулярную рассылку", callback.from_user.id)
    await close_question(callback, texts.BTN_SAVE)
    setting = await db.get_broadcast()
    await callback.bot.send_message(
        callback.from_user.id,
        texts.BROAD_SAVED.format(next=await next_run_text(db, setting, now)),
    )


@router.callback_query(
    StateFilter(BroadSetup), BroadCallback.filter(F.action == BroadAction.CANCEL)
)
async def step_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await close_question(callback, texts.BTN_CANCEL)
    await callback.bot.send_message(callback.from_user.id, texts.CANCELLED)


@router.callback_query(BroadCallback.filter())
async def stale_button(callback: CallbackQuery) -> None:
    """Кнопка из прошлого диалога (или бот перезапускался) — диалог начинается заново."""
    await callback.answer(texts.BROAD_STALE, show_alert=True)
