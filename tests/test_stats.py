"""Статистика /stat на заранее заполненной БД, с пограничными временами.

«Сейчас» = 07.12.2026 13:00 МСК (10:00 UTC). Тогда:
- вчера = 06.12 по Москве = [05.12 21:00 UTC, 06.12 21:00 UTC);
- 30 дней = 08.11–07.12 по Москве = [07.11 21:00 UTC, 07.12 21:00 UTC);
- 7 дней = 01.12–07.12 по Москве = [30.11 21:00 UTC, 07.12 21:00 UTC).
"""

from datetime import UTC, datetime

import pytest

from bot import texts
from bot.db import Database
from bot.services.stats import build_day_stat_text, build_stat_text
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
        week_first="01.12.2026",
        week_last="07.12.2026",
        week_users=5,  # все, кроме 5 и 6
        week_broadcasts=1,
        yesterday="06.12.2026",
        yesterday_users=3,
        yesterday_broadcasts=1,
    )


async def test_day_stat_text(db):
    assert await build_day_stat_text(db, parse_date("06.12.2026")) == texts.STAT_DAY.format(
        date="06.12.2026",
        total_users=6,  # все, кроме 2 (он пришёл уже 07.12)
        total_broadcasts=2,  # 1 и 5
        month_first="07.11.2026",
        month_last="06.12.2026",
        month_users=6,  # все, кроме 2; 6 (07.11 23:59:59) — уже в периоде
        month_broadcasts=1,  # рассылка 5 была 01.11
        week_first="30.11.2026",
        week_last="06.12.2026",
        week_users=4,  # 1, 3, 4, 7
        week_broadcasts=1,
        day_users=3,  # 1, 4, 7
        day_broadcasts=1,
    )


async def test_day_stat_total_is_on_date(db):
    # «Всего на 05.12» не включает то, что было позже: пользователи 3, 5, 6; рассылка только 5.
    text = await build_day_stat_text(db, parse_date("05.12.2026"))
    assert "Пользователей: 3\nОтправлено рассылок: 1" in text


async def test_day_stat_boundaries(db):
    def day_part(text: str) -> str:  # последний блок — «За ДД.ММ.ГГГГ»
        return text.rsplit("\n\n", 1)[1]

    # 07.12 по Москве начинается в 06.12 21:00 UTC — туда попадает только пользователь 2.
    text = await build_day_stat_text(db, parse_date("07.12.2026"))
    assert "Новых пользователей: 1" in day_part(text)
    # 05.12 по Москве: пользователь 3 (23:59:59 МСК).
    text = await build_day_stat_text(db, parse_date("05.12.2026"))
    assert "Новых пользователей: 1" in day_part(text)
    # День без пользователей и в будущем — за день нули, без ошибок.
    text = await build_day_stat_text(db, parse_date("01.01.2030"))
    assert "Новых пользователей: 0" in day_part(text)


async def test_stat_late_evening_uses_msk_date(db):
    # 07.12 23:30 МСК = 20:30 UTC: по UTC и по Москве ещё 7-е, вчера — 06.12.
    assert "За вчера</b> (06.12.2026)" in await build_stat_text(
        db, datetime(2026, 12, 7, 20, 30, tzinfo=UTC)
    )
    # 08.12 00:30 МСК = 07.12 21:30 UTC: по UTC ещё 7-е, а по Москве уже 8-е, вчера — 07.12.
    assert "За вчера</b> (07.12.2026)" in await build_stat_text(
        db, datetime(2026, 12, 7, 21, 30, tzinfo=UTC)
    )
