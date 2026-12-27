"""Разовая рассылка: диалог /broad_once и команды /broad_once_show, /broad_once_cancel.

Диалог — машина состояний aiogram (в памяти): дата → время → исключать ли нажавших
«Продолжить» в разделе подарка → сообщение → предпросмотр и «Сохранить» / «Отмена». Если рассылка
уже запланирована, сначала показывается она и кнопки «Заменить» / «Отменить» / «Оставить».
Прервать — /cancel или кнопкой «Отмена». Только для админов.

Роутер подключается раньше роутера /broad: тот отвечает на кнопки из прошлых диалогов.
"""

import logging
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.db import Database, ScheduledBroadcast
from bot.handlers.broadcast import (
    close_question,
    preview_and_confirm,
    receive_message,
    send_preview,
)
from bot.services.broadcast_once import is_due, message_of, send_at_utc
from bot.services.sender import MediaType
from bot.tg.filters import IsAdmin
from bot.tg.keyboards import (
    BroadAction,
    BroadCallback,
    broad_cancel_kb,
    broad_yes_no_kb,
    once_existing_kb,
)
from bot.timeutil import (
    format_date,
    format_dt_msk,
    now_utc,
    parse_date,
    parse_db_time,
    parse_time,
    today_msk,
)

logger = logging.getLogger(__name__)

router = Router(name="broadcast_once")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


class OnceSetup(StatesGroup):
    existing = State()  # рассылка уже запланирована: заменить / отменить / оставить
    date = State()
    time = State()
    exclude = State()
    message = State()
    confirm = State()


async def describe(db: Database, send_at: datetime, exclude: bool) -> str:
    return texts.ONCE_SETTINGS.format(
        send_at=format_dt_msk(send_at),
        exclude=texts.YES if exclude else texts.NO,
        count=await db.count_once_recipients(exclude),
    )


# --- Команды ---


@router.message(Command("broad_once", magic=F.args.is_(None)))
async def cmd_broad_once(message: Message, state: FSMContext, db: Database) -> None:
    await start_dialog(message, state, db)


# /broad_once с параметром — подсказка со списком команд.
@router.message(Command("broad_once", magic=F.args))
async def cmd_broad_once_args(message: Message) -> None:
    await message.answer(texts.ONCE_BAD_ARGS)


@router.message(Command("broad_once_show"))
async def cmd_broad_once_show(message: Message, db: Database) -> None:
    if await show_once(message, db) is None:
        await message.answer(texts.ONCE_NONE)


@router.message(Command("broad_once_cancel"))
async def cmd_broad_once_cancel(message: Message, db: Database) -> None:
    await cancel_once(message.bot, message.chat.id, db)


async def show_once(message: Message, db: Database) -> ScheduledBroadcast | None:
    """Показывает рассылку (настройки и сообщение). None — рассылки нет, ничего не отправлено."""
    once = await db.get_once()
    if once is None:
        return None
    if once.started:
        status = texts.ONCE_SHOW_RUNNING.format(delivered=once.counts.delivered)
    elif is_due(once, now_utc()):
        status = texts.ONCE_SHOW_WAITING
    else:
        status = texts.ONCE_SHOW_PLANNED
    await message.answer(
        texts.ONCE_SHOW.format(
            status=status,
            settings=await describe(db, parse_db_time(once.send_at), once.exclude_review_gift),
            created_at=format_dt_msk(parse_db_time(once.created_at)),
            created_by=once.created_by,
        )
    )
    await send_preview(message.bot, message.chat.id, message_of(once), None)  # без кнопок
    return once


async def cancel_once(bot: Bot, chat_id: int, db: Database) -> None:
    if await db.cancel_once():
        logger.info("Админ %d отменил разовую рассылку", chat_id)
        await bot.send_message(chat_id, texts.ONCE_CANCELLED)
    elif await db.get_once() is not None:
        await bot.send_message(chat_id, texts.ONCE_CANCEL_RUNNING)
    else:
        await bot.send_message(chat_id, texts.ONCE_NONE)


async def start_dialog(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    once = await db.get_once()
    if once is not None and once.started:
        await message.answer(texts.ONCE_RUNNING.format(delivered=once.counts.delivered))
        return
    if once is not None:
        await show_once(message, db)
        await state.set_state(OnceSetup.existing)
        await message.answer(texts.ONCE_EXISTING_ASK, reply_markup=once_existing_kb())
        return
    await ask_date(message.bot, message.chat.id, state)


async def ask_date(bot: Bot, chat_id: int, state: FSMContext) -> None:
    await state.set_state(OnceSetup.date)
    await bot.send_message(
        chat_id,
        texts.ONCE_ASK_DATE.format(example=format_date(today_msk())),
        reply_markup=broad_cancel_kb(),
    )


# --- Рассылка уже запланирована ---


@router.callback_query(OnceSetup.existing, BroadCallback.filter(F.action == BroadAction.REPLACE))
async def existing_replace(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await close_question(callback, texts.BTN_ONCE_REPLACE)
    await ask_date(callback.bot, callback.from_user.id, state)


@router.callback_query(OnceSetup.existing, BroadCallback.filter(F.action == BroadAction.DROP))
async def existing_drop(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await callback.answer()
    await state.clear()
    await close_question(callback, texts.BTN_ONCE_DROP)
    await cancel_once(callback.bot, callback.from_user.id, db)


@router.message(OnceSetup.existing)
async def existing_text(message: Message) -> None:
    await message.answer(texts.ONCE_EXISTING_WAIT, reply_markup=once_existing_kb())


# --- Шаги диалога ---


@router.message(OnceSetup.date)
async def step_date(message: Message, state: FSMContext) -> None:
    try:
        day = parse_date(message.text or "")
    except ValueError:
        await message.answer(
            texts.ONCE_BAD_DATE.format(example=format_date(today_msk())),
            reply_markup=broad_cancel_kb(),
        )
        return
    await state.update_data(date=day.isoformat())
    await state.set_state(OnceSetup.time)
    await message.answer(texts.ONCE_ASK_TIME, reply_markup=broad_cancel_kb())


@router.message(OnceSetup.time)
async def step_time(message: Message, state: FSMContext) -> None:
    try:
        at = parse_time(message.text or "")
    except ValueError:
        await message.answer(texts.BROAD_BAD_TIME, reply_markup=broad_cancel_kb())
        return
    data = await state.get_data()
    day = datetime.fromisoformat(data["date"]).date()
    await state.update_data(send_at=send_at_utc(day, at).isoformat())
    await state.set_state(OnceSetup.exclude)
    await message.answer(texts.ONCE_ASK_EXCLUDE, reply_markup=broad_yes_no_kb())


async def set_exclude(bot: Bot, chat_id: int, state: FSMContext, exclude: bool) -> None:
    await state.update_data(exclude=exclude)
    await state.set_state(OnceSetup.message)
    await bot.send_message(chat_id, texts.ONCE_ASK_MESSAGE, reply_markup=broad_cancel_kb())


@router.callback_query(
    OnceSetup.exclude, BroadCallback.filter(F.action.in_({BroadAction.YES, BroadAction.NO}))
)
async def step_exclude_button(
    callback: CallbackQuery, callback_data: BroadCallback, state: FSMContext
) -> None:
    await callback.answer()
    exclude = callback_data.action is BroadAction.YES
    await close_question(callback, texts.YES if exclude else texts.NO)
    await set_exclude(callback.bot, callback.from_user.id, state, exclude)


@router.message(OnceSetup.exclude)
async def step_exclude_text(message: Message, state: FSMContext) -> None:
    answer = (message.text or "").strip().lower()
    if answer not in (texts.ANSWER_YES, texts.ANSWER_NO):
        await message.answer(texts.BROAD_BAD_EXCLUDE, reply_markup=broad_yes_no_kb())
        return
    await set_exclude(message.bot, message.chat.id, state, answer == texts.ANSWER_YES)


@router.message(OnceSetup.message)
async def step_message(message: Message, state: FSMContext, db: Database) -> None:
    broadcast = await receive_message(message, state)
    if broadcast is None:
        return
    data = await state.get_data()
    send_at = datetime.fromisoformat(data["send_at"])
    header = texts.ONCE_PREVIEW.format(
        settings=await describe(db, send_at, data["exclude"]),
        now=texts.ONCE_PREVIEW_NOW if send_at <= now_utc() else "",
    )
    await preview_and_confirm(
        message, state, broadcast, None, header, texts.ONCE_CONFIRM, OnceSetup.confirm
    )  # объявление — без кнопок


@router.message(OnceSetup.confirm)
async def step_confirm_text(message: Message) -> None:
    await message.answer(texts.BROAD_CONFIRM_WAIT)


@router.callback_query(OnceSetup.confirm, BroadCallback.filter(F.action == BroadAction.SAVE))
async def step_save(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    await callback.answer()
    data = await state.get_data()
    await state.clear()
    await close_question(callback, texts.BTN_SAVE)
    now = now_utc()
    send_at = datetime.fromisoformat(data["send_at"])
    media_type = data["media_type"]
    saved = await db.save_once(
        send_at=send_at,
        exclude_review_gift=data["exclude"],
        text_html=data["text_html"],
        media_type=MediaType(media_type) if media_type else None,
        media_file_id=data["media_file_id"],
        created_by=callback.from_user.id,
        now=now,
    )
    if not saved:
        reply = texts.ONCE_SAVE_RUNNING
    elif send_at <= now:
        reply = texts.ONCE_SAVED_NOW
    else:
        reply = texts.ONCE_SAVED.format(send_at=format_dt_msk(send_at))
    if saved:
        logger.info("Админ %d запланировал разовую рассылку на %s", callback.from_user.id, send_at)
    await callback.bot.send_message(callback.from_user.id, reply)


@router.callback_query(StateFilter(OnceSetup), BroadCallback.filter(F.action == BroadAction.CANCEL))
async def step_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    keep = await state.get_state() == OnceSetup.existing.state
    await state.clear()
    await close_question(callback, texts.BTN_ONCE_KEEP if keep else texts.BTN_CANCEL)
    await callback.bot.send_message(callback.from_user.id, texts.CANCELLED)
