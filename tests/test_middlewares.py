import pytest
from aiogram.types import User

from bot.db import Database
from bot.tg.middlewares import SaveUserMiddleware


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


async def count_users(db: Database) -> int:
    async with db._conn.execute("SELECT COUNT(*) FROM users") as cur:
        return (await cur.fetchone())[0]


async def handler(event, data):
    return "handled"


async def test_saves_user_and_calls_handler(db):
    mw = SaveUserMiddleware(db)
    user = User(id=42, is_bot=False, first_name="A", username="alice")
    assert await mw(handler, object(), {"event_from_user": user}) == "handled"
    assert await count_users(db) == 1


async def test_skips_events_without_user_and_bots(db):
    mw = SaveUserMiddleware(db)
    bot_user = User(id=1, is_bot=True, first_name="B")
    assert await mw(handler, object(), {}) == "handled"
    assert await mw(handler, object(), {"event_from_user": bot_user}) == "handled"
    assert await count_users(db) == 0


async def test_returning_user_unblocks_broadcasts(db):
    mw = SaveUserMiddleware(db)
    user = User(id=42, is_bot=False, first_name="A")
    await db.add_user(42, None)
    await db.mark_broadcast_failed(42)  # рассылка не дошла: бот был заблокирован

    await mw(handler, object(), {"event_from_user": user})  # снова написал боту

    [row] = await db.all_users()
    assert row.broadcast_failed_at is None


async def test_db_error_does_not_block_handler(db):
    await db.close()  # любая операция с закрытой БД падает
    mw = SaveUserMiddleware(db)
    user = User(id=42, is_bot=False, first_name="A")
    assert await mw(handler, object(), {"event_from_user": user}) == "handled"
