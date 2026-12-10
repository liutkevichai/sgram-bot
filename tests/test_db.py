from datetime import UTC, datetime, timedelta, timezone

import pytest

from bot.db import MIGRATIONS, CachedPdf, DailyStatSetting, Database, utc_now_iso


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "data" / "bot.db")
    yield database
    await database.close()


async def fetch_users(db: Database):
    async with db._conn.execute(
        "SELECT user_id, username, first_seen, broadcast_sent, broadcast_at, "
        "broadcast_failed_at FROM users"
    ) as cur:
        return await cur.fetchall()


async def test_migrations_applied(db):
    assert await db.schema_version() == len(MIGRATIONS)


async def test_creates_parent_dir(tmp_path):
    path = tmp_path / "nested" / "dir" / "bot.db"
    database = await Database.connect(path)
    await database.close()
    assert path.exists()


async def test_reopen_keeps_data_and_version(tmp_path):
    path = tmp_path / "bot.db"
    database = await Database.connect(path)
    await database.add_user(1, "alice")
    await database.close()

    database = await Database.connect(path)
    try:
        assert await database.schema_version() == len(MIGRATIONS)
        assert len(await fetch_users(database)) == 1
    finally:
        await database.close()


async def test_newer_db_version_rejected(tmp_path):
    path = tmp_path / "bot.db"
    database = await Database.connect(path)
    await database._conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    await database.close()

    with pytest.raises(RuntimeError, match="новее"):
        await Database.connect(path)


async def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    # Сломанная миграция не должна оставить БД наполовину изменённой.
    path = tmp_path / "bot.db"
    database = await Database.connect(path)
    await database.add_user(1, "alice")
    await database.close()

    broken = "CREATE TABLE extra (id INTEGER); INSERT INTO no_such_table VALUES (1);"
    monkeypatch.setattr("bot.db.MIGRATIONS", (*MIGRATIONS, broken))
    with pytest.raises(Exception, match="no_such_table"):
        await Database.connect(path)

    monkeypatch.setattr("bot.db.MIGRATIONS", MIGRATIONS)
    database = await Database.connect(path)
    try:
        assert await database.schema_version() == len(MIGRATIONS)
        assert len(await fetch_users(database)) == 1
        async with database._conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'extra'"
        ) as cur:
            assert await cur.fetchone() is None
    finally:
        await database.close()


async def test_add_new_user(db):
    now = datetime(2026, 11, 27, 10, 15, 30, tzinfo=UTC)
    assert await db.add_user(42, "alice", now) is True
    assert await fetch_users(db) == [(42, "alice", "2026-11-27T10:15:30+00:00", 0, None, None)]


async def test_repeat_contact_does_not_change_record(db):
    first = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    await db.add_user(42, "alice", first)
    assert await db.add_user(42, "alice_new", first + timedelta(days=1)) is False
    assert await fetch_users(db) == [(42, "alice", "2026-11-27T10:00:00+00:00", 0, None, None)]


async def test_user_without_username(db):
    await db.add_user(7, None)
    [(user_id, username, *_)] = await fetch_users(db)
    assert (user_id, username) == (7, None)


def test_utc_now_iso_converts_to_utc():
    msk = timezone(timedelta(hours=3))
    assert utc_now_iso(datetime(2026, 11, 27, 13, 0, tzinfo=msk)) == "2026-11-27T10:00:00+00:00"


def test_utc_now_iso_default_is_utc():
    assert utc_now_iso().endswith("+00:00")


async def test_daily_stat_settings(db):
    assert await db.get_daily_stat(1) is None
    await db.set_daily_stat(1, "09:00")
    assert await db.get_daily_stat(1) == DailyStatSetting(1, "09:00", None)

    await db.mark_daily_stat_sent(1, "2026-12-08")
    # Смена времени без sent_date не трогает дату последнего отчёта.
    await db.set_daily_stat(1, "07:30")
    assert await db.get_daily_stat(1) == DailyStatSetting(1, "07:30", "2026-12-08")
    await db.set_daily_stat(1, "08:00", "2026-12-09")
    assert await db.get_daily_stat(1) == DailyStatSetting(1, "08:00", "2026-12-09")


async def test_daily_stat_subscribers(db):
    await db.set_daily_stat(2, "10:00")
    await db.set_daily_stat(1, "09:00")
    await db.set_daily_stat(3, None)  # выключено
    assert [s.admin_id for s in await db.daily_stat_subscribers()] == [1, 2]


async def test_daily_stat_survives_reopen(tmp_path):
    path = tmp_path / "bot.db"
    database = await Database.connect(path)
    await database.set_daily_stat(1, "09:00")
    await database.close()
    database = await Database.connect(path)
    try:
        assert (await database.get_daily_stat(1)).time == "09:00"
    finally:
        await database.close()


async def fetch_review_gift(db: Database, user_id: int) -> str | None:
    async with db._conn.execute(
        "SELECT review_gift_at FROM users WHERE user_id = ?", (user_id,)
    ) as cur:
        return (await cur.fetchone())[0]


async def test_migration_3_adds_review_gift_to_existing_db(tmp_path, monkeypatch):
    # БД в состоянии до этапа 9 (версия 2) с пользователем и настройками.
    path = tmp_path / "bot.db"
    monkeypatch.setattr("bot.db.MIGRATIONS", MIGRATIONS[:2])
    database = await Database.connect(path)
    await database.add_user(1, "alice", datetime(2026, 12, 1, tzinfo=UTC))
    await database.set_daily_stat(1, "09:00")
    await database.close()

    monkeypatch.setattr("bot.db.MIGRATIONS", MIGRATIONS)
    database = await Database.connect(path)
    try:
        assert await database.schema_version() == len(MIGRATIONS)
        assert await fetch_users(database) == [
            (1, "alice", "2026-12-01T00:00:00+00:00", 0, None, None)
        ]
        assert await fetch_review_gift(database, 1) is None
        assert (await database.get_daily_stat(1)).time == "09:00"
    finally:
        await database.close()


async def test_mark_review_gift_keeps_first_time(db):
    await db.add_user(42, "alice")
    first = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    assert await db.mark_review_gift(42, first) is True
    assert await db.mark_review_gift(42, first + timedelta(days=1)) is False
    assert await fetch_review_gift(db, 42) == "2026-12-10T09:00:00+00:00"


async def test_mark_review_gift_unknown_user_does_nothing(db):
    assert await db.mark_review_gift(999) is False
    assert await fetch_users(db) == []


async def test_pdf_cache_roundtrip(db):
    assert await db.get_pdf("guide.pdf") is None
    await db.save_pdf("guide.pdf", "FILE1", 1000, 1700000000.5)
    assert await db.get_pdf("guide.pdf") == CachedPdf("FILE1", 1000, 1700000000.5)


async def test_pdf_cache_update(db):
    await db.save_pdf("guide.pdf", "FILE1", 1000, 1.0)
    await db.save_pdf("guide.pdf", "FILE2", 2000, 2.0)
    assert await db.get_pdf("guide.pdf") == CachedPdf("FILE2", 2000, 2.0)
