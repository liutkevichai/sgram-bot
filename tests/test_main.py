"""Точка входа: выход при ошибках настройки и порядок остановки бота."""

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot import __main__ as entry
from bot.config import ConfigError, Settings
from bot.db import Database
from bot.services.scheduler import Scheduler

PAST = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        bot_token="123:abc",
        manager_url="https://t.me/manager",
        channel_url="https://t.me/channel",
        pdf_dir=tmp_path / "files",
        db_path=tmp_path / "bot.db",
        admin_ids=frozenset({901}),
    )


@pytest.fixture
def bot(monkeypatch) -> MagicMock:
    """Вместо настоящего бота: в Telegram тесты не ходят."""
    fake = MagicMock(
        send_message=AsyncMock(),
        get_me=AsyncMock(return_value=MagicMock(username="test_bot")),
    )
    fake.session.close = AsyncMock()
    monkeypatch.setattr(entry, "Bot", MagicMock(return_value=fake))
    return fake


async def test_config_error_exits_with_code_1(bot, monkeypatch, caplog):
    monkeypatch.setattr(entry, "load_settings", MagicMock(side_effect=ConfigError("нет BOT_TOKEN")))
    with pytest.raises(SystemExit) as exc:
        await entry.main()
    assert exc.value.code == 1
    assert "нет BOT_TOKEN" in caplog.text
    entry.Bot.assert_not_called()


async def test_catalog_error_exits_with_code_1(bot, settings, monkeypatch, caplog):
    monkeypatch.setattr(entry, "load_settings", lambda: settings)  # папки с каталогом нет
    with pytest.raises(SystemExit) as exc:
        await entry.main()
    assert exc.value.code == 1
    assert "Ошибка каталога PDF" in caplog.text
    entry.Bot.assert_not_called()


async def test_shutdown_order_during_broadcast(bot, settings, monkeypatch):
    """Остановка посреди рассылки: планировщик → рассылка → Telegram → БД.

    Планировщик — первым, чтобы не запустил новую рассылку; Telegram и БД — последними:
    они нужны рассылке. Сама рассылка остаётся в БД и продолжится после перезапуска.
    """
    db = await Database.connect(settings.db_path)
    await db.add_user(1, None, PAST)
    await db.save_once(
        send_at=PAST,
        exclude_review_gift=False,
        text_html="Скидки",
        media_type=None,
        media_file_id=None,
        created_by=901,
        now=PAST,
    )
    await db.close()

    stopped: list[str] = []
    sending = asyncio.Event()

    async def hang_until_cancelled(*args, **kwargs):
        sending.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append("рассылка")

    run_scheduler, close_db = Scheduler.run, Database.close

    async def recorded_run(self):
        try:
            await run_scheduler(self)
        finally:
            stopped.append("планировщик")

    async def recorded_close(self):
        stopped.append("БД")
        await close_db(self)

    async def poll_until_broadcast_started(_bot):
        await sending.wait()  # затем опрос заканчивается, как при остановке бота

    bot.send_message.side_effect = hang_until_cancelled
    bot.session.close.side_effect = lambda: stopped.append("Telegram")
    dispatcher = MagicMock(start_polling=AsyncMock(side_effect=poll_until_broadcast_started))
    with monkeypatch.context() as m:
        m.setattr(entry, "load_settings", lambda: settings)
        m.setattr(entry, "load_catalog", lambda _: MagicMock(guides=[], instructions=[]))
        m.setattr(entry, "setup_commands", AsyncMock())
        m.setattr(entry, "Dispatcher", MagicMock(return_value=dispatcher))
        m.setattr(Scheduler, "run", recorded_run)
        m.setattr(Database, "close", recorded_close)
        async with asyncio.timeout(5):
            await entry.main()

    assert stopped == ["планировщик", "рассылка", "Telegram", "БД"]

    db = await Database.connect(settings.db_path)
    once = await db.get_once()
    await db.close()
    assert once is not None and once.started
