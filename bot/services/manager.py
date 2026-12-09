"""Аккаунт менеджера: вход по QR-коду, список контактов, проверка входа, выход.

Зачем это нужно. Бот (Bot API) не видит чужих чатов, а рассылкам нужно знать, кто уже
переписывается с менеджером, чтобы не писать этим людям. Поэтому бот входит в аккаунт
менеджера как ещё одно «устройство» — через Client API Telegram (тот же протокол MTProto,
которым пользуются обычные приложения Telegram). Для этого используется библиотека Telethon.

Термины Telethon, которые встречаются ниже:
- **TelegramClient** — «клиент», то есть программа-приложение Telegram, работающая от имени
  пользователя (здесь — менеджера). Ему нужны `api_id` и `api_hash` с my.telegram.org.
- **Сессия** (session) — файл `data/manager.session` (база SQLite), в котором Telethon хранит
  ключ авторизации. Пока файл цел и менеджер не завершил сеанс в «Устройствах», бот входит
  без кода и пароля. Файл = полный доступ к аккаунту, поэтому права — только владельцу.
- **Вход по QR-коду** — Telegram выдаёт одноразовый токен-ссылку `tg://login?token=…`;
  её рисуют QR-кодом, менеджер сканирует его в «Настройки → Устройства → Подключить
  устройство», и сессия становится авторизованной. Токен живёт ~30 секунд, потом нужен новый.
- **Облачный пароль** (2FA) — если он включён, после сканирования Telegram требует ещё и его.

Что бот делает в аккаунте менеджера: только **читает** список диалогов и записную книжку
контактов. Переписку не читает, ничего не отправляет и не удаляет. Подключается к Telegram
только на время входа и обновления списка, затем отключается.

Если вход потерян (менеджер завершил сеанс, Telegram сбросил подозрительный вход), рассылки
продолжают работать по последнему сохранённому списку, а админы один раз получают уведомление.
"""

import asyncio
import io
import logging
import os
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import StrEnum
from html import escape
from pathlib import Path
from typing import Any

import segno
from aiogram import Bot
from telethon import TelegramClient, functions, types
from telethon.errors import (
    AuthKeyError,
    PasswordHashInvalidError,
    SessionPasswordNeededError,
    UnauthorizedError,
)

from bot import texts
from bot.config import Settings
from bot.db import Database, utc_now_iso
from bot.timeutil import format_day_msk, format_day_time_msk, parse_db_time, to_msk

logger = logging.getLogger(__name__)

# --- Ключи в таблице state ---
STATE_STATUS = "manager_status"  # STATUS_CONNECTED / STATUS_LOST / NULL — не подключён
STATE_NAME = "manager_name"  # «Имя (@username)» подключённого аккаунта
STATE_LOST_AT = "manager_lost_at"  # когда обнаружена потеря входа, UTC
STATE_CONTACTS_AT = "manager_contacts_updated_at"  # когда обновлён список контактов, UTC
STATE_CHECK_DATE = "manager_check_date"  # московская дата последней ежедневной проверки

STATUS_CONNECTED = "connected"
STATUS_LOST = "lost"

# Ежедневная проверка входа и обновление списка — в это время по Москве (с догоном за день).
CHECK_TIME = time(8, 0)
# После сбоя сети не долбим Telegram каждые 30 секунд, а ждём.
RETRY_DELAY = timedelta(minutes=10)
# Сколько ждать сканирования QR-кода и ввода облачного пароля.
QR_LOGIN_TIMEOUT = timedelta(minutes=3)
PASSWORD_TIMEOUT = timedelta(minutes=5)

# Как бот называется в списке «Устройства» у менеджера. Telethon передаёт эти поля Telegram
# при подключении — по ним менеджер узнает сеанс бота и при необходимости завершит его.
DEVICE_MODEL = "SexyGram bot"
SYSTEM_VERSION = "server"
APP_VERSION = "sgram-bot"

# Тип функции, создающей клиент Telethon: принимает receive_updates (bool), возвращает клиент.
# По умолчанию это ManagerAccount._make_client (настоящий TelegramClient);
# в тестах передаётся своя функция, возвращающая заглушку, поэтому тип результата — Any.
ClientFactory = Callable[[bool], Any]


class ManagerSessionLost(Exception):
    """Сессия менеджера недействительна: нужно войти заново (/manager_login)."""


class LoginBusyError(Exception):
    """Вход в аккаунт менеджера уже выполняет другой админ."""


class AlreadyConnectedError(Exception):
    """Аккаунт менеджера уже подключён (например, другим админом, пока этот читал инструкцию)."""


class WaitResult(StrEnum):
    """Чем закончилось ожидание сканирования QR-кода."""

    LOGGED_IN = "logged_in"  # отсканировали, вход выполнен
    PASSWORD_NEEDED = "password"  # отсканировали, но включён облачный пароль
    EXPIRED = "expired"  # QR-код истёк — нужен новый


class LogoutResult(StrEnum):
    LOGGED_OUT = "logged_out"  # Telegram завершил сеанс бота
    LOCAL_ONLY = "local_only"  # Telegram недоступен: сессия удалена только у бота
    NOT_CONNECTED = "not_connected"  # подключения и так не было


@dataclass(frozen=True, slots=True)
class ManagerStatus:
    """Состояние аккаунта менеджера для /admin."""

    configured: bool
    status: str | None
    name: str | None
    lost_at: datetime | None
    contacts_count: int
    contacts_updated_at: datetime | None


# --- Вспомогательные функции ---


def make_qr_png(url: str) -> bytes:
    """Картинка QR-кода (PNG) со ссылкой для входа `tg://login?token=…`.

    Рисуется на сервере библиотекой segno: отдавать токен входа стороннему сайту-генератору
    нельзя — по нему можно войти в аккаунт менеджера.
    """
    buf = io.BytesIO()
    # scale — размер одного «квадратика» в пикселях, border — белая рамка (нужна сканерам).
    segno.make(url, error="m").save(buf, kind="png", scale=10, border=4)
    return buf.getvalue()


def display_name(user: Any) -> str:
    """«Имя Фамилия (@username)» пользователя Telegram (объект `types.User` Telethon)."""
    name = " ".join(part for part in (user.first_name, user.last_name) if part) or str(user.id)
    return f"{name} (@{user.username})" if user.username else name


def is_person(entity: Any) -> bool:
    """Живой пользователь — не бот, не группа, не канал и не сам менеджер («Избранное»).

    В Telethon у собеседника тип `types.User`; у групп и каналов — `types.Chat`/`types.Channel`.
    Флаги `bot` и `is_self` Telegram присылает в самом объекте пользователя.
    """
    return isinstance(entity, types.User) and not entity.bot and not entity.is_self


def person_ids(entities: Iterable[Any]) -> set[int]:
    """Telegram id живых пользователей из набора собеседников / контактов."""
    return {entity.id for entity in entities if is_person(entity)}


async def fetch_contact_ids(client: TelegramClient) -> set[int]:
    """«Контакты менеджера»: собеседники в личных диалогах + записная книжка.

    Telegram id пользователя одинаков для бота и для аккаунта менеджера, поэтому эти id
    можно прямо сравнивать с `users.user_id` в БД бота.
    """
    # iter_dialogs() — список чатов менеджера (как на главном экране Telegram, включая архив).
    # Telethon сам подгружает его порциями по 100 и, если Telegram просит подождать
    # (FloodWait до 60 с), ждёт сам. Сообщения из чатов не читаются — нужен только собеседник
    # (dialog.entity).
    dialog_entities = [dialog.entity async for dialog in client.iter_dialogs()]
    # contacts.getContacts — записная книжка менеджера (в том числе те, с кем нет переписки).
    # hash=0 — «у нас нет кешированной копии, пришлите весь список».
    result = await client(functions.contacts.GetContactsRequest(hash=0))
    return person_ids(dialog_entities) | person_ids(getattr(result, "users", ()))


# --- Одна попытка входа ---


class LoginAttempt:
    """Вход по QR-коду: от нажатия «Показать QR-код» до успеха, отмены или таймаута.

    У попытки свой клиент Telethon, подключённый всё время входа: Telegram сообщает
    об успешном сканировании через это же соединение (событие UpdateLoginToken).
    """

    def __init__(self, client: Any, admin_id: int) -> None:
        self.client = client
        self.admin_id = admin_id  # кто начал вход: только он может его отменить
        self.user: Any = None  # аккаунт менеджера после успешного входа
        self.task: asyncio.Task | None = None  # фоновая задача, показывающая QR-код
        self._qr: Any = None  # объект QRLogin Telethon: текущий токен и его срок

    @property
    def expires(self) -> datetime:
        """Когда истекает текущий QR-код (UTC). Telegram даёт ~30 секунд."""
        return self._qr.expires

    async def start(self) -> str:
        """Подключается к Telegram и получает первый токен. Возвращает ссылку для QR-кода."""
        # connect() — только установка шифрованного соединения с сервером Telegram;
        # входа ещё нет, сессия пустая.
        await self.client.connect()
        # qr_login() вызывает auth.exportLoginToken: Telegram выдаёт токен и срок его жизни.
        self._qr = await self.client.qr_login()
        return self._qr.url

    async def new_qr(self) -> str:
        """Старый QR-код истёк — запрашивает новый токен (recreate) и возвращает ссылку."""
        await self._qr.recreate()
        return self._qr.url

    async def wait_scan(self, seconds: float) -> WaitResult:
        """Ждёт сканирования не дольше `seconds` секунд."""
        try:
            # wait() ждёт от Telegram сообщения «токен принят» и завершает вход. Он должен
            # выполняться в момент сканирования, иначе вход не завершится, — поэтому бот
            # ждёт непрерывно, прерываясь только чтобы выпустить новый QR-код.
            self.user = await self._qr.wait(timeout=max(seconds, 1.0))
        except TimeoutError:
            return WaitResult.EXPIRED
        except SessionPasswordNeededError:
            # QR-код отсканирован, но на аккаунте включён облачный пароль (2FA).
            return WaitResult.PASSWORD_NEEDED
        return WaitResult.LOGGED_IN

    async def check_password(self, password: str) -> bool:
        """Завершает вход облачным паролем. False — пароль неверный (можно повторить)."""
        try:
            # sign_in(password=…) — Telethon сам запрашивает параметры пароля у Telegram
            # (account.getPassword) и отправляет не пароль, а доказательство его знания (SRP).
            # Сам пароль никуда не сохраняется.
            self.user = await self.client.sign_in(password=password)
        except PasswordHashInvalidError:
            return False
        return True

    async def close(self) -> None:
        """Останавливает фоновую задачу (если вызвано не из неё) и отключается от Telegram."""
        if self.task is not None and self.task is not asyncio.current_task():
            self.task.cancel()
        await _disconnect(self.client)


async def _disconnect(client: Any) -> None:
    """Отключает клиент Telethon. Сбой при отключении не важен — только в лог."""
    try:
        # disconnect() закрывает соединение и файл сессии (Telethon перед этим сохраняет его).
        await client.disconnect()
    except Exception:
        logger.exception("Аккаунт менеджера: ошибка при отключении клиента Telethon")


# --- Аккаунт менеджера целиком ---


class ManagerAccount:
    """Всё о подключённом аккаунте менеджера. Один объект на всё время работы бота."""

    def __init__(
        self, settings: Settings, db: Database, client_factory: ClientFactory | None = None
    ) -> None:
        self._settings = settings
        self._db = db
        self._client_factory = client_factory or self._make_client
        # Файл сессии один, поэтому обновление списка и выход не должны идти одновременно.
        self._lock = asyncio.Lock()
        self.login: LoginAttempt | None = None  # текущая попытка входа, если идёт
        self._retry_at: datetime | None = None  # после сбоя сети — не раньше этого времени

    @property
    def configured(self) -> bool:
        return self._settings.manager_configured

    @property
    def session_path(self) -> Path:
        return self._settings.manager_session_path

    def _make_client(self, receive_updates: bool) -> TelegramClient:
        """Создаёт клиент Telethon для аккаунта менеджера.

        Внимание: уже конструктор создаёт файл сессии (пустой), поэтому клиент создаётся
        только тогда, когда действительно нужен.
        """
        client = TelegramClient(
            # Путь к файлу сессии (SQLite). Telethon хранит в нём ключ авторизации.
            str(self.session_path),
            self._settings.telegram_api_id,
            self._settings.telegram_api_hash,
            # Как бот выглядит в «Настройки → Устройства» у менеджера.
            device_model=DEVICE_MODEL,
            system_version=SYSTEM_VERSION,
            app_version=APP_VERSION,
            lang_code="ru",
            system_lang_code="ru",
            # Обновления (новые сообщения и т. п.) нужны только при входе по QR-коду:
            # о сканировании Telegram сообщает обновлением. Для чтения списка — не нужны.
            receive_updates=receive_updates,
            # Не ждать бесконечно, если Telegram недоступен: несколько попыток и ошибка.
            connection_retries=2,
        )
        # По умолчанию Telethon записывает в файл сессии всех встреченных людей (id, username,
        # телефон) для своего кеша. Нам это не нужно, а лишние личные данные хранить незачем.
        client.session.save_entities = False
        return client

    def _delete_session_file(self) -> None:
        """Удаляет файл сессии (и служебный журнал SQLite рядом, если остался)."""
        for path in (self.session_path, Path(f"{self.session_path}-journal")):
            with suppress(FileNotFoundError):
                path.unlink()

    # --- Состояние ---

    async def status(self) -> ManagerStatus:
        lost_at = await self._db.get_state(STATE_LOST_AT)
        updated_at = await self._db.get_state(STATE_CONTACTS_AT)
        return ManagerStatus(
            configured=self.configured,
            status=await self._db.get_state(STATE_STATUS),
            name=await self._db.get_state(STATE_NAME),
            lost_at=parse_db_time(lost_at) if lost_at else None,
            contacts_count=await self._db.count_manager_contacts(),
            contacts_updated_at=parse_db_time(updated_at) if updated_at else None,
        )

    async def connected_name(self) -> str | None:
        """Имя подключённого аккаунта, если вход сейчас действует; иначе None."""
        if await self._db.get_state(STATE_STATUS) != STATUS_CONNECTED:
            return None
        return await self._db.get_state(STATE_NAME) or ""

    # --- Вход ---

    async def begin_login(self, admin_id: int) -> LoginAttempt:
        """Начинает новую попытку входа. Возвращает её; QR-код ещё не запрошен.

        Если этот же админ уже начинал вход, старая попытка отменяется. Если вход выполняет
        другой админ — LoginBusyError; если аккаунт уже подключён — AlreadyConnectedError.
        """
        if self.login is not None:
            if self.login.admin_id != admin_id:
                raise LoginBusyError
            await self.abort_login()
        async with self._lock:
            # Пока ждали замок, другой админ мог начать вход или уже подключить аккаунт.
            # Проверяем под замком: иначе удалили бы файл сессии рабочего подключения.
            if self.login is not None:
                raise LoginBusyError
            if await self._db.get_state(STATE_STATUS) == STATUS_CONNECTED:
                raise AlreadyConnectedError
            # Вход всегда — с чистой сессии: старый файл после потери входа бесполезен
            # (Telegram его ключ больше не принимает).
            self._delete_session_file()
            self.login = LoginAttempt(self._client_factory(True), admin_id)
        return self.login

    def is_expected_account(self, user: Any) -> bool:
        """Тот ли аккаунт отсканировал QR-код. Без MANAGER_USER_ID подходит любой."""
        expected = self._settings.manager_user_id
        return expected is None or user.id == expected

    async def reject_login(self, attempt: LoginAttempt) -> None:
        """Отсканировал не тот аккаунт: выйти из него в Telegram и удалить сессию.

        api_id/api_hash не привязаны к аккаунту, поэтому войти может любой, кто отсканирует
        код. Чужой вход сразу завершается — бот не хранит доступ к постороннему аккаунту.
        """
        logger.warning(
            "Аккаунт менеджера: отсканировал не тот аккаунт (%s, ожидался %s) — выходим",
            attempt.user.id,
            self._settings.manager_user_id,
        )
        try:
            # auth.logOut: сеанс бота пропадает из «Устройств» у этого аккаунта.
            await attempt.client.log_out()
        except Exception:
            logger.exception("Аккаунт менеджера: не удалось выйти из чужого аккаунта")
        await self._finish_attempt(attempt)
        async with self._lock:
            self._delete_session_file()

    async def complete_login(self, attempt: LoginAttempt, now: datetime) -> int | None:
        """Вход выполнен (`attempt.user` заполнен): сохраняет состояние и загружает контакты.

        Возвращает число контактов; None — список загрузить не удалось (вход при этом
        остаётся в силе, список обновится при ежедневной проверке).
        """
        try:
            # Файл сессии = доступ к аккаунту: права только для владельца (на Linux — rw-------).
            with suppress(OSError):
                os.chmod(self.session_path, 0o600)
            await self._db.set_state(STATE_STATUS, STATUS_CONNECTED)
            await self._db.set_state(STATE_NAME, display_name(attempt.user))
            await self._db.set_state(STATE_LOST_AT, None)
            self._retry_at = None
            logger.info("Аккаунт менеджера подключён: %s", attempt.user.id)
            try:
                # Клиент попытки ещё подключён — используем его же, без повторного входа.
                ids = await fetch_contact_ids(attempt.client)
            except Exception:
                logger.exception("Аккаунт менеджера: не удалось загрузить контакты после входа")
                return None
            await self._db.replace_manager_contacts(ids, STATE_CONTACTS_AT, utc_now_iso(now))
            logger.info("Аккаунт менеджера: контактов — %d", len(ids))
            return len(ids)
        finally:
            await self._finish_attempt(attempt)

    async def abort_login(self, admin_id: int | None = None) -> bool:
        """Отменяет идущий вход (только свой, если указан `admin_id`). True — было что отменять.

        Незавершённая сессия удаляется: в ней нет авторизации, хранить её незачем.
        """
        attempt = self.login
        if attempt is None or (admin_id is not None and attempt.admin_id != admin_id):
            return False
        await self._finish_attempt(attempt)
        if attempt.user is None:
            async with self._lock:
                self._delete_session_file()
        return True

    async def _finish_attempt(self, attempt: LoginAttempt) -> None:
        if self.login is attempt:
            self.login = None
        await attempt.close()

    # --- Список контактов ---

    async def update_contacts(self, now: datetime) -> int:
        """Подключается к аккаунту, заново загружает список и заменяет его в БД.

        Возвращает число контактов. Сессия недействительна — ManagerSessionLost; сбой сети
        и прочие ошибки — как есть (список в БД при этом не меняется).
        """
        async with self._lock:
            if not self.session_path.exists():
                raise ManagerSessionLost("файла сессии нет")
            client = self._client_factory(False)
            try:
                await client.connect()
                # is_user_authorized() делает лёгкий запрос к Telegram и возвращает False,
                # если ключ из файла сессии больше не принимается (вход потерян).
                if not await client.is_user_authorized():
                    raise ManagerSessionLost("сессия больше не авторизована")
                ids = await fetch_contact_ids(client)
            except (UnauthorizedError, AuthKeyError) as e:
                # Ошибки Telegram «401 Unauthorized» (сеанс завершён, ключ не зарегистрирован,
                # аккаунт удалён) и AUTH_KEY_DUPLICATED (сессию использовали с двух мест
                # одновременно) — войти по этой сессии больше нельзя.
                raise ManagerSessionLost(str(e)) from e
            finally:
                await _disconnect(client)
        await self._db.replace_manager_contacts(ids, STATE_CONTACTS_AT, utc_now_iso(now))
        logger.info("Аккаунт менеджера: список обновлён, контактов — %d", len(ids))
        return len(ids)

    async def mark_lost(self, bot: Bot, now: datetime) -> None:
        """Отмечает потерю входа и один раз уведомляет всех админов."""
        if await self._db.get_state(STATE_STATUS) == STATUS_LOST:
            return
        async with self._lock:
            self._delete_session_file()
        await self._db.set_state(STATE_STATUS, STATUS_LOST)
        await self._db.set_state(STATE_LOST_AT, utc_now_iso(now))
        logger.warning("Аккаунт менеджера: вход потерян")

        updated_at = await self._db.get_state(STATE_CONTACTS_AT)
        if updated_at:
            text = texts.MANAGER_LOST_ALERT.format(date=format_day_msk(parse_db_time(updated_at)))
        else:
            text = texts.MANAGER_LOST_ALERT_NO_LIST
        for admin_id in sorted(self._settings.admin_ids):
            try:
                await bot.send_message(admin_id, text)
            except Exception:
                logger.exception(
                    "Не удалось уведомить админа %s о потере входа менеджера", admin_id
                )

    async def refresh(self, bot: Bot, now: datetime) -> int | None:
        """Обновляет список, если вход действует (для рассылок с исключением и проверки).

        Потеря входа — отметка и уведомление админам. Возвращает число контактов или None,
        если обновить не удалось (тогда используется последний сохранённый список).
        Сбой сети пробрасывается, чтобы вызывающий решил, когда повторить.
        """
        if (
            not self.configured
            or self.login is not None
            or await self._db.get_state(STATE_STATUS) != STATUS_CONNECTED
        ):
            return None
        try:
            return await self.update_contacts(now)
        except ManagerSessionLost as e:
            logger.warning("Аккаунт менеджера: сессия недействительна: %s", e)
            await self.mark_lost(bot, now)
            return None

    async def daily_check(self, bot: Bot, now: datetime) -> None:
        """Действие планировщика: раз в день (CHECK_TIME по Москве) проверяет вход и
        обновляет список. Пропущенное за сегодня догоняет; после сбоя сети повторяет
        не раньше чем через RETRY_DELAY.
        """
        if not self.configured:
            return
        now_msk = to_msk(now)
        today = now_msk.date().isoformat()
        if now_msk.time() < CHECK_TIME or await self._db.get_state(STATE_CHECK_DATE) == today:
            return
        if self._retry_at is not None and now < self._retry_at:
            return
        try:
            await self.refresh(bot, now)
        except Exception:
            logger.exception("Аккаунт менеджера: проверка не удалась, повторим позже")
            self._retry_at = now + RETRY_DELAY
            return
        self._retry_at = None
        await self._db.set_state(STATE_CHECK_DATE, today)

    # --- Выход ---

    async def logout(self) -> LogoutResult:
        """Выходит из аккаунта менеджера и удаляет сессию. Список контактов в БД остаётся."""
        await self.abort_login()
        status = await self._db.get_state(STATE_STATUS)
        result = LogoutResult.NOT_CONNECTED if status is None else LogoutResult.LOCAL_ONLY
        async with self._lock:
            # Без TELEGRAM_API_ID/HASH к Telegram не подключиться — только удаляем файл.
            if self.session_path.exists() and self.configured:
                client = self._client_factory(False)
                try:
                    await client.connect()
                    if await client.is_user_authorized():
                        # log_out() вызывает auth.logOut: Telegram завершает сеанс бота
                        # (он пропадает из «Устройств» у менеджера), затем Telethon сам
                        # удаляет файл сессии. False — Telegram отказал.
                        if await client.log_out():
                            result = LogoutResult.LOGGED_OUT
                    else:
                        # Сеанс уже недействителен — завершать на стороне Telegram нечего.
                        result = LogoutResult.LOGGED_OUT
                except Exception:
                    logger.exception("Аккаунт менеджера: не удалось выйти через Telegram")
                finally:
                    await _disconnect(client)
            elif status == STATUS_LOST:
                result = LogoutResult.LOGGED_OUT
            # Даже если Telegram недоступен, у бота доступа к аккаунту больше не будет.
            self._delete_session_file()
        await self._db.set_state(STATE_STATUS, None)
        await self._db.set_state(STATE_NAME, None)
        await self._db.set_state(STATE_LOST_AT, None)
        logger.info("Аккаунт менеджера отключён (%s)", result)
        return result

    async def close(self) -> None:
        """При остановке бота: прервать идущий вход."""
        await self.abort_login()


def status_text(status: ManagerStatus) -> str:
    """Строка состояния аккаунта менеджера для /admin."""
    if not status.configured:
        return texts.MANAGER_STATUS_NOT_CONFIGURED
    updated = (
        format_day_time_msk(status.contacts_updated_at)
        if status.contacts_updated_at
        else texts.MANAGER_LIST_NEVER
    )
    name = escape(status.name or "")
    if status.status == STATUS_CONNECTED:
        return texts.MANAGER_STATUS_CONNECTED.format(
            name=name, count=status.contacts_count, updated=updated
        )
    if status.status == STATUS_LOST:
        lost = format_day_msk(status.lost_at) if status.lost_at else "?"
        return texts.MANAGER_STATUS_LOST.format(
            lost=lost, count=status.contacts_count, updated=updated
        )
    if status.contacts_updated_at:
        return texts.MANAGER_STATUS_OFF_WITH_LIST.format(
            count=status.contacts_count, updated=updated
        )
    return texts.MANAGER_STATUS_OFF
