"""Аккаунт менеджера (этап 9): Telethon заменяется заглушкой, реальный аккаунт не нужен."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from telethon import types
from telethon.errors import (
    AuthKeyDuplicatedError,
    AuthKeyUnregisteredError,
    PasswordHashInvalidError,
    SessionPasswordNeededError,
)

from bot import texts
from bot.config import ConfigError, Settings, parse_manager_user_id, parse_telegram_api
from bot.db import Database, utc_now_iso
from bot.handlers import manager as manager_handlers
from bot.services.manager import (
    STATE_CHECK_DATE,
    STATE_STATUS,
    STATUS_CONNECTED,
    STATUS_LOST,
    AlreadyConnectedError,
    LoginAttempt,
    LoginBusyError,
    LogoutResult,
    ManagerAccount,
    ManagerSessionLost,
    WaitResult,
    display_name,
    fetch_contact_ids,
    make_qr_png,
    person_ids,
    status_text,
)
from bot.timeutil import MSK

ADMINS = frozenset({1, 2})


def msk(hour: int, minute: int = 0, day: int = 8) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).astimezone(UTC)


def user(user_id: int, *, bot: bool = False, is_self: bool = False, **kw) -> types.User:
    """Пользователь Telegram в том виде, в каком его возвращает Telethon."""
    return types.User(id=user_id, bot=bot, is_self=is_self, **kw)


GROUP = SimpleNamespace(id=-100)  # не types.User — группа или канал


# --- Заглушки Telethon ---


class FakeQR:
    """Заглушка QRLogin: `outcomes` — что по очереди вернёт или выбросит wait()."""

    def __init__(self, outcomes) -> None:
        self.outcomes = list(outcomes)
        self.recreated = 0
        self.url = "tg://login?token=0"
        self.expires = datetime.now(UTC) + timedelta(seconds=30)

    async def recreate(self) -> None:
        self.recreated += 1
        self.url = f"tg://login?token={self.recreated}"

    async def wait(self, timeout=None):  # noqa: ASYNC109 — как у Telethon
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class FakeClient:
    """Заглушка TelegramClient с нужными боту методами."""

    def __init__(
        self,
        *,
        authorized=True,
        dialogs=(),
        contacts=(),
        qr=None,
        password="secret",
        error=None,
        log_out_result=True,
    ) -> None:
        self.authorized = authorized
        self.dialogs = list(dialogs)
        self.contacts = list(contacts)
        self.qr = qr
        self.password = password
        self.error = error  # выбрасывается при чтении диалогов
        self.log_out_result = log_out_result
        self.connected = False
        self.logged_out = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def is_user_authorized(self):
        return self.authorized

    async def qr_login(self):
        return self.qr

    async def sign_in(self, password):
        if password != self.password:
            raise PasswordHashInvalidError(request=None)
        return user(77, first_name="Менеджер")

    async def iter_dialogs(self):
        if self.error:
            raise self.error
        for entity in self.dialogs:
            yield SimpleNamespace(entity=entity)

    async def __call__(self, request):
        return SimpleNamespace(users=self.contacts)

    async def log_out(self):
        self.logged_out = True
        return self.log_out_result


def make_settings(
    tmp_path: Path, configured: bool = True, manager_user_id: int | None = None
) -> Settings:
    return Settings(
        bot_token="123:abc",
        manager_url="https://t.me/manager",
        channel_url="https://t.me/channel",
        pdf_dir=None,
        db_path=tmp_path / "bot.db",
        admin_ids=ADMINS,
        telegram_api_id=12345 if configured else None,
        telegram_api_hash="hash" if configured else None,
        manager_user_id=manager_user_id,
    )


def make_account(settings: Settings, db: Database, client: FakeClient) -> ManagerAccount:
    def factory(receive_updates: bool) -> FakeClient:
        # Настоящий TelegramClient создаёт файл сессии уже в конструкторе.
        settings.manager_session_path.touch()
        return client

    return ManagerAccount(settings, db, client_factory=factory)


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


async def connect_account(db: Database, settings: Settings) -> None:
    """Состояние «аккаунт подключён»: файл сессии есть, статус в БД."""
    settings.manager_session_path.touch()
    await db.set_state(STATE_STATUS, STATUS_CONNECTED)


def make_bot() -> MagicMock:
    sent = SimpleNamespace(message_id=500)
    return MagicMock(
        send_message=AsyncMock(),
        send_photo=AsyncMock(return_value=sent),
        edit_message_media=AsyncMock(),
        delete_message=AsyncMock(),
    )


def sent_texts(bot: MagicMock) -> list[str]:
    return [c.args[1] for c in bot.send_message.await_args_list]


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


# --- Настройки ---


def test_telegram_api_optional():
    assert parse_telegram_api("", "") == (None, None)
    assert parse_telegram_api("12345", "abc") == (12345, "abc")


@pytest.mark.parametrize(("api_id", "api_hash"), [("123", ""), ("", "abc"), ("12a", "abc")])
def test_telegram_api_invalid(api_id, api_hash):
    with pytest.raises(ConfigError):
        parse_telegram_api(api_id, api_hash)


def test_manager_user_id():
    assert parse_manager_user_id("") is None
    assert parse_manager_user_id("77") == 77
    with pytest.raises(ConfigError, match="MANAGER_USER_ID"):
        parse_manager_user_id("@manager")


def test_session_path_next_to_db(tmp_path):
    assert make_settings(tmp_path).manager_session_path == tmp_path / "manager.session"


# --- Список контактов ---


def test_person_ids_only_people():
    entities = [user(10), user(11, bot=True), user(12, is_self=True), GROUP, user(13)]
    assert person_ids(entities) == {10, 13}


async def test_fetch_contact_ids_merges_dialogs_and_address_book():
    client = FakeClient(
        dialogs=[user(10), user(11, bot=True), GROUP, user(12, is_self=True)],
        contacts=[user(10), user(20), user(21, bot=True)],
    )
    assert await fetch_contact_ids(client) == {10, 20}


async def test_replace_contacts_replaces_whole_list(db):
    await db.replace_manager_contacts([1, 2, 3], "k", "2026-12-08T05:00:00+00:00")
    await db.replace_manager_contacts([3, 4], "k", "2026-12-09T05:00:00+00:00")
    assert await db.manager_contact_ids() == {3, 4}
    assert await db.count_manager_contacts() == 2
    assert await db.get_state("k") == "2026-12-09T05:00:00+00:00"


def test_make_qr_png():
    assert make_qr_png("tg://login?token=abc").startswith(b"\x89PNG")


def test_display_name():
    assert display_name(user(1, first_name="Анна", last_name="К", username="anna")) == (
        "Анна К (@anna)"
    )
    assert display_name(user(1, first_name="Анна")) == "Анна"


# --- Попытка входа ---


async def test_attempt_logged_in():
    me = user(77, first_name="Менеджер")
    attempt = LoginAttempt(FakeClient(qr=FakeQR([me])), admin_id=1)
    assert await attempt.start() == "tg://login?token=0"
    assert await attempt.wait_scan(30) == WaitResult.LOGGED_IN
    assert attempt.user is me


async def test_attempt_qr_expired_then_new_code():
    attempt = LoginAttempt(FakeClient(qr=FakeQR([TimeoutError()])), admin_id=1)
    await attempt.start()
    assert await attempt.wait_scan(30) == WaitResult.EXPIRED
    assert await attempt.new_qr() == "tg://login?token=1"


async def test_attempt_password_needed():
    qr = FakeQR([SessionPasswordNeededError(request=None)])
    attempt = LoginAttempt(FakeClient(qr=qr), admin_id=1)
    await attempt.start()
    assert await attempt.wait_scan(30) == WaitResult.PASSWORD_NEEDED
    assert not await attempt.check_password("wrong")
    assert await attempt.check_password("secret")
    assert attempt.user.id == 77


# --- Вход целиком ---


async def test_login_saves_status_and_contacts(tmp_path, db):
    settings = make_settings(tmp_path)
    client = FakeClient(qr=FakeQR([user(77, first_name="Менеджер")]), dialogs=[user(10), GROUP])
    account = make_account(settings, db, client)

    attempt = await account.begin_login(admin_id=1)
    await attempt.start()
    await attempt.wait_scan(30)
    assert await account.complete_login(attempt, msk(10)) == 1

    status = await account.status()
    assert (status.status, status.name, status.contacts_count) == (STATUS_CONNECTED, "Менеджер", 1)
    assert account.login is None
    assert not client.connected  # после входа клиент отключается
    assert await account.connected_name() == "Менеджер"


async def test_login_busy_for_other_admin(tmp_path, db):
    account = make_account(make_settings(tmp_path), db, FakeClient(qr=FakeQR([])))
    await account.begin_login(admin_id=1)
    with pytest.raises(LoginBusyError):
        await account.begin_login(admin_id=2)
    # Другой админ не может отменить чужой вход, свой — может.
    assert not await account.abort_login(admin_id=2)
    assert await account.abort_login(admin_id=1)
    assert account.login is None


async def test_login_refused_when_already_connected(tmp_path, db):
    """Другой админ уже подключил аккаунт: старая кнопка не должна удалить рабочую сессию."""
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    account = make_account(settings, db, FakeClient(qr=FakeQR([])))
    with pytest.raises(AlreadyConnectedError):
        await account.begin_login(admin_id=1)
    assert settings.manager_session_path.exists()
    assert account.login is None


async def test_abort_deletes_unfinished_session(tmp_path, db):
    settings = make_settings(tmp_path)
    account = make_account(settings, db, FakeClient(qr=FakeQR([])))
    await account.begin_login(admin_id=1)
    assert settings.manager_session_path.exists()
    await account.abort_login()
    assert not settings.manager_session_path.exists()


# --- Обновление списка и потеря входа ---


async def test_update_contacts(tmp_path, db):
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    client = FakeClient(dialogs=[user(10)], contacts=[user(20)])
    account = make_account(settings, db, client)
    assert await account.update_contacts(msk(8)) == 2
    assert await db.manager_contact_ids() == {10, 20}
    assert not client.connected


async def test_update_contacts_without_session_file(tmp_path, db):
    account = make_account(make_settings(tmp_path), db, FakeClient())
    with pytest.raises(ManagerSessionLost):
        await account.update_contacts(msk(8))


@pytest.mark.parametrize(
    "client",
    [
        FakeClient(authorized=False),
        FakeClient(error=AuthKeyUnregisteredError(request=None)),
        FakeClient(error=AuthKeyDuplicatedError(request=None)),
    ],
    ids=["not-authorized", "auth-key-unregistered", "auth-key-duplicated"],
)
async def test_update_contacts_session_invalid(tmp_path, db, client):
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    with pytest.raises(ManagerSessionLost):
        await make_account(settings, db, client).update_contacts(msk(8))


async def test_lost_login_notifies_admins_once_and_keeps_list(tmp_path, db):
    settings = make_settings(tmp_path)
    await db.replace_manager_contacts(
        [10, 11], "manager_contacts_updated_at", utc_now_iso(msk(8, day=3))
    )
    await connect_account(db, settings)
    account = make_account(settings, db, FakeClient(authorized=False))
    bot = make_bot()

    assert await account.refresh(bot, msk(9)) is None
    assert await account.refresh(bot, msk(10)) is None  # уже потерян — не обновляем

    expected = texts.MANAGER_LOST_ALERT.format(date="03.12")
    assert sent_texts(bot) == [expected, expected]  # каждому из двух админов, один раз
    assert await db.get_state(STATE_STATUS) == STATUS_LOST
    assert await db.manager_contact_ids() == {10, 11}  # рассылки идут по старому списку
    assert not settings.manager_session_path.exists()


async def test_daily_check_once_per_day(tmp_path, db):
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    client = FakeClient(dialogs=[user(10)])
    account = make_account(settings, db, client)
    account.update_contacts = AsyncMock(wraps=account.update_contacts)
    bot = make_bot()

    await account.daily_check(bot, msk(7, 59))  # рано
    account.update_contacts.assert_not_awaited()
    await account.daily_check(bot, msk(9, 30))  # догон пропущенного
    await account.daily_check(bot, msk(12))  # сегодня уже проверяли
    assert account.update_contacts.await_count == 1
    assert await db.get_state(STATE_CHECK_DATE) == "2026-12-08"
    await account.daily_check(bot, msk(8, day=9))
    assert account.update_contacts.await_count == 2


async def test_daily_check_network_error_retried_later(tmp_path, db):
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    account = make_account(settings, db, FakeClient(error=ConnectionError("нет сети")))
    bot = make_bot()

    await account.daily_check(bot, msk(8))
    assert await db.get_state(STATE_CHECK_DATE) is None
    assert await db.get_state(STATE_STATUS) == STATUS_CONNECTED  # сбой сети — не потеря входа

    account._client_factory = lambda receive_updates: FakeClient(dialogs=[user(10)])
    await account.daily_check(bot, msk(8, 5))  # раньше чем через 10 минут — не пробуем
    assert await db.get_state(STATE_CHECK_DATE) is None
    await account.daily_check(bot, msk(8, 11))
    assert await db.get_state(STATE_CHECK_DATE) == "2026-12-08"
    assert await db.manager_contact_ids() == {10}


async def test_daily_check_skipped_when_not_configured(tmp_path, db):
    settings = make_settings(tmp_path, configured=False)
    account = ManagerAccount(settings, db)
    await account.daily_check(make_bot(), msk(9))
    assert await db.get_state(STATE_CHECK_DATE) is None


# --- Выход ---


async def test_logout(tmp_path, db):
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    await db.replace_manager_contacts([10], "manager_contacts_updated_at", "2026-12-08")
    client = FakeClient()
    account = make_account(settings, db, client)

    assert await account.logout() == LogoutResult.LOGGED_OUT
    assert client.logged_out
    assert not settings.manager_session_path.exists()
    assert await db.get_state(STATE_STATUS) is None
    assert await db.manager_contact_ids() == {10}  # список остаётся


async def test_logout_telegram_unreachable(tmp_path, db):
    settings = make_settings(tmp_path)
    await connect_account(db, settings)
    client = FakeClient()
    client.connect = AsyncMock(side_effect=ConnectionError("нет сети"))
    account = make_account(settings, db, client)
    assert await account.logout() == LogoutResult.LOCAL_ONLY
    assert not settings.manager_session_path.exists()


async def test_logout_not_connected(tmp_path, db):
    account = make_account(make_settings(tmp_path), db, FakeClient())
    assert await account.logout() == LogoutResult.NOT_CONNECTED


# --- Состояние для /admin ---


async def test_status_text_variants(tmp_path, db):
    assert status_text(await ManagerAccount(make_settings(tmp_path, False), db).status()) == (
        texts.MANAGER_STATUS_NOT_CONFIGURED
    )
    account = ManagerAccount(make_settings(tmp_path), db)
    assert status_text(await account.status()) == texts.MANAGER_STATUS_OFF

    await db.replace_manager_contacts(
        [1, 2], "manager_contacts_updated_at", utc_now_iso(msk(8, 55, day=4))
    )
    await db.set_state(STATE_STATUS, STATUS_CONNECTED)
    await db.set_state("manager_name", "Анна <@anna>")
    assert status_text(await account.status()) == texts.MANAGER_STATUS_CONNECTED.format(
        name="Анна &lt;@anna&gt;", count=2, updated="04.12 в 08:55"
    )


# --- Фоновая задача показа QR-кода ---


async def run_login(
    tmp_path, db, client: FakeClient, manager_user_id: int | None = None
) -> tuple[MagicMock, FSMContext, ManagerAccount]:
    account = make_account(make_settings(tmp_path, manager_user_id=manager_user_id), db, client)
    attempt = await account.begin_login(admin_id=1)
    bot, state = make_bot(), make_state()
    await state.set_state(manager_handlers.ManagerLogin.qr)
    await manager_handlers.run_qr_login(bot, 1, attempt, state, account)
    return bot, state, account


async def test_qr_login_refreshes_code_until_scanned(tmp_path, db):
    me = user(77, first_name="Менеджер", username="mgr")
    client = FakeClient(qr=FakeQR([TimeoutError(), me]), dialogs=[user(10)])
    bot, state, account = await run_login(tmp_path, db, client)

    bot.send_photo.assert_awaited_once()
    bot.edit_message_media.assert_awaited_once()  # QR-код истёк и обновлён в том же сообщении
    bot.delete_message.assert_awaited_once_with(1, 500)  # после сканирования удалён
    assert sent_texts(bot) == [
        texts.MANAGER_LOGIN_OK.format(name="Менеджер (@mgr)", user_id=77),
        texts.MANAGER_CONTACTS_LOADED.format(count=1),
    ]
    assert await state.get_state() is None
    assert account.login is None


async def test_qr_login_expected_account_accepted(tmp_path, db):
    client = FakeClient(qr=FakeQR([user(77, first_name="Менеджер")]))
    bot, _, account = await run_login(tmp_path, db, client, manager_user_id=77)
    assert sent_texts(bot)[0] == texts.MANAGER_LOGIN_OK.format(name="Менеджер", user_id=77)
    assert await account.connected_name() == "Менеджер"
    assert not client.logged_out


async def test_qr_login_wrong_account_rejected(tmp_path, db):
    """Отсканировал не менеджер: бот выходит из чужого аккаунта и ничего не сохраняет."""
    client = FakeClient(qr=FakeQR([user(55, first_name="Иван")]), dialogs=[user(10)])
    bot, state, account = await run_login(tmp_path, db, client, manager_user_id=77)
    assert sent_texts(bot) == [texts.MANAGER_WRONG_ACCOUNT.format(name="Иван")]
    assert client.logged_out
    assert not client.connected
    assert not account.session_path.exists()
    assert await db.get_state(STATE_STATUS) is None
    assert await db.manager_contact_ids() == set()
    assert account.login is None
    assert await state.get_state() is None


async def test_qr_login_times_out(tmp_path, db, monkeypatch):
    monkeypatch.setattr(manager_handlers, "QR_LOGIN_TIMEOUT", timedelta(0))
    bot, state, account = await run_login(tmp_path, db, FakeClient(qr=FakeQR([])))
    assert sent_texts(bot) == [texts.MANAGER_QR_TIMEOUT]
    bot.delete_message.assert_awaited_once_with(1, 500)
    assert account.login is None
    assert await state.get_state() is None


async def test_qr_login_password_not_entered(tmp_path, db, monkeypatch):
    monkeypatch.setattr(manager_handlers, "PASSWORD_TIMEOUT", timedelta(0))
    qr = FakeQR([SessionPasswordNeededError(request=None)])
    bot, state, account = await run_login(tmp_path, db, FakeClient(qr=qr))
    assert sent_texts(bot) == [texts.MANAGER_PASSWORD_ASK, texts.MANAGER_PASSWORD_TIMEOUT]
    assert account.login is None


async def test_qr_login_telegram_error(tmp_path, db):
    client = FakeClient(qr=FakeQR([]))
    client.connect = AsyncMock(side_effect=ConnectionError("нет сети"))
    bot, state, account = await run_login(tmp_path, db, client)
    assert sent_texts(bot) == [texts.MANAGER_LOGIN_FAILED]
    assert account.login is None
