"""Подключение аккаунта менеджера: /manager_login (вход по QR-коду) и /manager_logout.

Сама работа с Telegram от имени менеджера (Telethon) — в `bot/services/manager.py`;
здесь — диалог с админом в боте.

Как идёт вход:
1. `/manager_login` — инструкция и кнопки «Показать QR-код» / «Отмена».
2. «Показать QR-код» — запускается фоновая задача `run_qr_login`: она подключается
   к Telegram, присылает картинку QR-кода и, пока код не отсканировали, заменяет картинку
   новой (QR-код Telegram живёт ~30 секунд). Через 3 минуты без сканирования — «Время вышло».
   Задача фоновая, чтобы бот всё это время отвечал на другие сообщения.
3. После сканирования QR-сообщение удаляется, бот сообщает имя подключённого аккаунта
   и загружает список контактов.
4. Если на аккаунте включён облачный пароль, бот просит его прислать, сразу удаляет
   сообщение с паролем и завершает вход.

Шаги диалога хранятся в машине состояний (FSM) aiogram, в памяти: после перезапуска
бота незаконченный вход начинается заново.
"""

import asyncio
import logging
from contextlib import suppress
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InputMediaPhoto, Message

from bot import texts
from bot.services.manager import (
    PASSWORD_TIMEOUT,
    QR_LOGIN_TIMEOUT,
    AlreadyConnectedError,
    LoginAttempt,
    LoginBusyError,
    LogoutResult,
    ManagerAccount,
    WaitResult,
    display_name,
    make_qr_png,
)
from bot.tg.filters import IsAdmin
from bot.tg.keyboards import (
    LoginAction,
    ManagerLoginCallback,
    manager_cancel_kb,
    manager_login_kb,
)
from bot.timeutil import format_time, now_utc, to_msk

logger = logging.getLogger(__name__)

router = Router(name="manager")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

# Сколько ждать сканирования одного QR-кода, прежде чем выпустить новый. Обычно ждём до срока
# кода от Telegram (~30 с); границы защищают от расхождения часов сервера и Telegram.
MIN_QR_WAIT = 5.0
MAX_QR_WAIT = 30.0


class ManagerLogin(StatesGroup):
    """Шаги диалога /manager_login."""

    confirm = State()  # показана инструкция, ждём «Показать QR-код»
    qr = State()  # показан QR-код, ждём сканирования
    password = State()  # ждём облачный пароль


def _qr_photo(url: str) -> BufferedInputFile:
    return BufferedInputFile(make_qr_png(url), filename="qr.png")


async def _delete_message(bot: Bot, chat_id: int, message_id: int | None) -> None:
    if message_id is not None:
        with suppress(TelegramBadRequest):
            await bot.delete_message(chat_id, message_id)


async def cancel_login(
    bot: Bot, chat_id: int, state: FSMContext, manager: ManagerAccount, admin_id: int
) -> bool:
    """Прерывает вход этого админа: отключает клиент Telethon, удаляет QR-код, сбрасывает
    шаг диалога. True — было что отменять.
    """
    had_state = await state.get_state() is not None
    qr_message_id = (await state.get_data()).get("qr_message_id")
    aborted = await manager.abort_login(admin_id)
    await state.clear()
    await _delete_message(bot, chat_id, qr_message_id)
    return aborted or had_state


async def finish_login(
    bot: Bot, chat_id: int, attempt: LoginAttempt, state: FSMContext, manager: ManagerAccount
) -> None:
    """Вход выполнен: сообщить админу, загрузить контакты, закрыть попытку.

    Если задан MANAGER_USER_ID, а отсканировал другой аккаунт, — выйти из него и сообщить.
    """
    await state.clear()
    if not manager.is_expected_account(attempt.user):
        await manager.reject_login(attempt)
        await bot.send_message(
            chat_id, texts.MANAGER_WRONG_ACCOUNT.format(name=escape(display_name(attempt.user)))
        )
        return
    try:
        await bot.send_message(
            chat_id,
            texts.MANAGER_LOGIN_OK.format(
                name=escape(display_name(attempt.user)), user_id=attempt.user.id
            ),
        )
    finally:
        # complete_login сохраняет вход, загружает контакты и отключает клиент Telethon —
        # даже если сообщение выше отправить не удалось.
        count = await manager.complete_login(attempt, now_utc())
    if count is None:
        await bot.send_message(chat_id, texts.MANAGER_CONTACTS_FAILED)
    else:
        await bot.send_message(chat_id, texts.MANAGER_CONTACTS_LOADED.format(count=count))


async def run_qr_login(
    bot: Bot, chat_id: int, attempt: LoginAttempt, state: FSMContext, manager: ManagerAccount
) -> None:
    """Фоновая задача: показывает и обновляет QR-код, пока его не отсканируют.

    При отмене (/cancel, «Отмена») задачу снимает `cancel_login` — он же и убирает за ней.
    """
    qr_message_id: int | None = None
    try:
        deadline = now_utc() + QR_LOGIN_TIMEOUT
        caption = texts.MANAGER_QR_CAPTION.format(until=format_time(to_msk(deadline).time()))
        # Подключение к Telegram и первый токен входа (ссылка tg://login?token=…).
        url = await attempt.start()
        sent = await bot.send_photo(
            chat_id, _qr_photo(url), caption=caption, reply_markup=manager_cancel_kb()
        )
        qr_message_id = sent.message_id
        await state.update_data(qr_message_id=qr_message_id)

        while True:
            now = now_utc()
            if now >= deadline:
                await _delete_message(bot, chat_id, qr_message_id)
                await manager.abort_login()
                await state.clear()
                await bot.send_message(chat_id, texts.MANAGER_QR_TIMEOUT)
                return
            until_expiry = (attempt.expires - now).total_seconds()
            timeout = min(
                max(until_expiry, MIN_QR_WAIT), MAX_QR_WAIT, (deadline - now).total_seconds()
            )
            result = await attempt.wait_scan(timeout)
            if result != WaitResult.EXPIRED:
                break
            if now_utc() < deadline:
                # Код истёк — новый токен и новая картинка в том же сообщении.
                url = await attempt.new_qr()
                await bot.edit_message_media(
                    InputMediaPhoto(media=_qr_photo(url), caption=caption),
                    chat_id=chat_id,
                    message_id=qr_message_id,
                    reply_markup=manager_cancel_kb(),
                )

        # QR-код отсканирован — картинка больше не нужна.
        await _delete_message(bot, chat_id, qr_message_id)
        await state.update_data(qr_message_id=None)

        if result == WaitResult.PASSWORD_NEEDED:
            await state.set_state(ManagerLogin.password)
            await bot.send_message(chat_id, texts.MANAGER_PASSWORD_ASK)
            # Дальше вход завершает хендлер пароля и снимает эту задачу. Если пароль так
            # и не прислали — по истечении времени прерываем вход.
            await asyncio.sleep(PASSWORD_TIMEOUT.total_seconds())
            await manager.abort_login()
            await state.clear()
            await bot.send_message(chat_id, texts.MANAGER_PASSWORD_TIMEOUT)
            return

        await finish_login(bot, chat_id, attempt, state, manager)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Вход в аккаунт менеджера не удался")
        await _delete_message(bot, chat_id, qr_message_id)
        await manager.abort_login()
        await state.clear()
        with suppress(Exception):
            await bot.send_message(chat_id, texts.MANAGER_LOGIN_FAILED)


# --- /manager_login ---


@router.message(Command("manager_login"))
async def cmd_manager_login(message: Message, state: FSMContext, manager: ManagerAccount) -> None:
    if not manager.configured:
        await message.answer(texts.MANAGER_NOT_CONFIGURED)
        return
    name = await manager.connected_name()
    if name is not None:
        await message.answer(texts.MANAGER_ALREADY_CONNECTED.format(name=escape(name)))
        return
    admin_id = message.from_user.id
    if manager.login is not None and manager.login.admin_id != admin_id:
        await message.answer(texts.MANAGER_LOGIN_BUSY)
        return
    # Повторный /manager_login посреди своего же входа — начинаем заново.
    await cancel_login(message.bot, message.chat.id, state, manager, admin_id)
    await state.set_state(ManagerLogin.confirm)
    await message.answer(texts.MANAGER_LOGIN_INSTRUCTION, reply_markup=manager_login_kb())


# --- /manager_logout ---


@router.message(Command("manager_logout"))
async def cmd_manager_logout(message: Message, state: FSMContext, manager: ManagerAccount) -> None:
    await cancel_login(message.bot, message.chat.id, state, manager, message.from_user.id)
    result = await manager.logout()
    if result == LogoutResult.NOT_CONNECTED:
        await message.answer(texts.MANAGER_LOGOUT_NOT_CONNECTED)
    elif result == LogoutResult.LOCAL_ONLY:
        await message.answer(texts.MANAGER_LOGOUT_LOCAL)
    else:
        count = (await manager.status()).contacts_count
        await message.answer(texts.MANAGER_LOGOUT_OK.format(count=count))


# --- Кнопки и пароль ---


@router.callback_query(
    ManagerLoginCallback.filter(F.action == LoginAction.SHOW_QR), ManagerLogin.confirm
)
async def show_qr(callback: CallbackQuery, state: FSMContext, manager: ManagerAccount) -> None:
    await callback.answer()
    chat_id = callback.message.chat.id
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    try:
        attempt = await manager.begin_login(callback.from_user.id)
    except LoginBusyError:
        await state.clear()
        await callback.message.answer(texts.MANAGER_LOGIN_BUSY)
        return
    except AlreadyConnectedError:
        # Пока этот админ читал инструкцию, аккаунт подключил другой.
        await state.clear()
        name = await manager.connected_name() or ""
        await callback.message.answer(texts.MANAGER_ALREADY_CONNECTED.format(name=escape(name)))
        return
    await state.set_state(ManagerLogin.qr)
    # Задачу храним в попытке: её снимают отмена, повторный вход и остановка бота.
    attempt.task = asyncio.create_task(
        run_qr_login(callback.bot, chat_id, attempt, state, manager), name="manager-qr-login"
    )


@router.callback_query(
    ManagerLoginCallback.filter(F.action == LoginAction.CANCEL), StateFilter(ManagerLogin)
)
async def cancel_button(
    callback: CallbackQuery, state: FSMContext, manager: ManagerAccount
) -> None:
    await callback.answer()
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await cancel_login(
        callback.bot, callback.message.chat.id, state, manager, callback.from_user.id
    )
    await callback.message.answer(texts.MANAGER_LOGIN_CANCELLED)


@router.callback_query(ManagerLoginCallback.filter())
async def outdated_button(callback: CallbackQuery) -> None:
    """Кнопка из старого сообщения: диалог уже закончился или бот перезапускался."""
    await callback.answer(texts.MANAGER_LOGIN_OUTDATED, show_alert=True)


# Известные команды (/cancel, /stat, /start…) сюда не доходят: их раньше ловят свои хендлеры
# (роутеры admin и start подключены раньше, /manager_login и /manager_logout объявлены выше).
# Любой другой текст — пароль, даже если начинается с «/»: иначе он остался бы в чате.
@router.message(ManagerLogin.password, F.text)
async def got_password(message: Message, state: FSMContext, manager: ManagerAccount) -> None:
    # Пароль не должен оставаться в переписке — удаляем сразу, ещё до проверки.
    with suppress(TelegramBadRequest):
        await message.delete()
    attempt = manager.login
    if attempt is None or attempt.admin_id != message.from_user.id:
        await state.clear()
        await message.answer(texts.MANAGER_LOGIN_OUTDATED)
        return
    try:
        ok = await attempt.check_password(message.text)
    except Exception:
        logger.exception("Вход в аккаунт менеджера: ошибка при проверке пароля")
        await manager.abort_login()
        await state.clear()
        await message.answer(texts.MANAGER_LOGIN_FAILED)
        return
    if not ok:
        await message.answer(texts.MANAGER_PASSWORD_WRONG)
        return
    await finish_login(message.bot, message.chat.id, attempt, state, manager)


@router.message(ManagerLogin.password)
async def password_not_text(message: Message) -> None:
    # Пароль могли прислать подписью к фото и т. п. — тоже не оставляем в чате.
    with suppress(TelegramBadRequest):
        await message.delete()
    await message.answer(texts.MANAGER_PASSWORD_NOT_TEXT)
