"""Статистика /stat на заранее заполненной БД, с пограничными временами.

«Сейчас» = 07.12.2026 13:00 МСК (10:00 UTC). Тогда:
- вчера = 06.12 по Москве = [05.12 21:00 UTC, 06.12 21:00 UTC);
- 30 дней = 08.11–07.12 по Москве = [07.11 21:00 UTC, 07.12 21:00 UTC).
"""

from datetime import UTC, datetime

import pytest

from bot import texts
from bot.db import Database
from bot.stats import build_day_stat_text, build_stat_text
from bot.timeutil import msk_days_to_utc, parse_date

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)

# user_id: (first_seen UTC, broadcast_sent, broadcast_at UTC)
USERS = {
    1: ("2026-12-06T20:59:59+00:00", 1, "2026-12-06T10:00:00+00:00"),  # 06.12 23:59:59 МСК
    2: ("2026-12-06T21:00:00+00:00", 0, None),  # 07.12 00:00 МСК — уже сегодня
    3: ("2026-12-05T20:59:59+00:00", 0, None),  # 05.12 23:59:59 МСК — позавчера
    4: ("2026-12-05T21:00:00+00:00", 0, None),  # 06.12 00:00 МСК — вчера
    5: ("2026-11-07T21:00:00+00:00", 1, "2026-11-01T10:00:00+00:00"),  # 08.11 00:00 — 1-й из 30
    6: ("2026-11-07T20:59:59+00:00", 0, None),  # 07.11 23:59:59 — 31-й день, вне периода
    # Не доставлено (broadcast_sent = 0), хотя время стоит, — не считается рассылкой.
    7: ("2026-12-06T10:00:00+00:00", 0, "2026-12-06T10:00:00+00:00"),
}


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    await database._conn.executemany(
        "INSERT INTO users (user_id, first_seen, broadcast_sent, broadcast_at) VALUES (?, ?, ?, ?)",
        [(uid, *row) for uid, row in USERS.items()],
    )
    await database._conn.commit()
    yield database
    await database.close()


async def test_counts_total(db):
    assert await db.count_users() == 7
    assert await db.count_broadcasts() == 2


async def test_counts_yesterday_msk(db):
    start, end = msk_days_to_utc(parse_date("06.12.2026"))
    assert await db.count_users(start, end) == 3  # 1, 4, 7
    assert await db.count_broadcasts(start, end) == 1  # 1


async def test_counts_30_days_msk(db):
    start, end = msk_days_to_utc(parse_date("08.11.2026"), parse_date("07.12.2026"))
    assert await db.count_users(start, end) == 6  # все, кроме 6
    assert await db.count_broadcasts(start, end) == 1  # рассылка 5 была 01.11


async def test_empty_db_gives_zeros(tmp_path):
    database = await Database.connect(tmp_path / "empty.db")
    try:
        text = await build_stat_text(database, NOW)
    finally:
        await database.close()
    assert "Пользователей: 0" in text
    assert "Новых пользователей: 0" in text


async def test_stat_text(db):
    assert await build_stat_text(db, NOW) == texts.STAT.format(
        total_users=7,
        total_broadcasts=2,
        month_first="08.11.2026",
        month_last="07.12.2026",
        month_users=6,
        month_broadcasts=1,
        yesterday="06.12.2026",
        yesterday_users=3,
        yesterday_broadcasts=1,
    )


async def test_day_stat_text(db):
    assert await build_day_stat_text(db, parse_date("06.12.2026")) == texts.STAT_DAY.format(
        date="06.12.2026", users=3, broadcasts=1
    )


async def test_day_stat_boundaries(db):
    # 07.12 по Москве начинается в 06.12 21:00 UTC — туда попадает только пользователь 2.
    assert "Новых пользователей: 1" in await build_day_stat_text(db, parse_date("07.12.2026"))
    # 05.12 по Москве: пользователь 3 (23:59:59 МСК).
    assert "Новых пользователей: 1" in await build_day_stat_text(db, parse_date("05.12.2026"))
    # День без пользователей и в будущем — нули, без ошибок.
    assert "Новых пользователей: 0" in await build_day_stat_text(db, parse_date("01.01.2030"))


async def test_stat_late_evening_uses_msk_date(db):
    # 07.12 23:30 МСК = 20:30 UTC: по UTC и по Москве ещё 7-е, вчера — 06.12.
    assert "За вчера</b> (06.12.2026)" in await build_stat_text(
        db, datetime(2026, 12, 7, 20, 30, tzinfo=UTC)
    )
    # 08.12 00:30 МСК = 07.12 21:30 UTC: по UTC ещё 7-е, а по Москве уже 8-е, вчера — 07.12.
    assert "За вчера</b> (07.12.2026)" in await build_stat_text(
        db, datetime(2026, 12, 7, 21, 30, tzinfo=UTC)
    )
