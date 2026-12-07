from datetime import UTC, date, datetime, time

import pytest

from bot.db import utc_now_iso
from bot.timeutil import (
    format_date,
    format_dt_msk,
    format_time,
    msk_days_to_utc,
    parse_date,
    parse_db_time,
    parse_time,
    today_msk,
)


def test_msk_day_boundaries_in_utc():
    start, end = msk_days_to_utc(date(2026, 12, 4))
    assert start == datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 4, 21, 0, tzinfo=UTC)


def test_msk_range_of_several_days():
    start, end = msk_days_to_utc(date(2026, 11, 5), date(2026, 12, 4))
    assert start == datetime(2026, 11, 4, 21, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 4, 21, 0, tzinfo=UTC)


def test_late_evening_msk_belongs_to_same_msk_day():
    # 23:30 МСК 04.12 = 20:30 UTC 04.12 — это ещё 4 декабря по Москве.
    late = datetime(2026, 12, 4, 20, 30, tzinfo=UTC)
    start, end = msk_days_to_utc(date(2026, 12, 4))
    assert start <= late < end
    assert today_msk(late) == date(2026, 12, 4)


def test_early_morning_msk_is_next_day_while_utc_is_previous():
    # 00:30 МСК 05.12 = 21:30 UTC 04.12 — по Москве уже 5 декабря.
    early = datetime(2026, 12, 4, 21, 30, tzinfo=UTC)
    assert today_msk(early) == date(2026, 12, 5)
    start, _ = msk_days_to_utc(date(2026, 12, 5))
    assert early >= start


def test_range_matches_db_strings():
    """Строки БД сравниваются с границами диапазона как строки — формат должен совпадать."""
    start, end = msk_days_to_utc(date(2026, 12, 4))
    inside = utc_now_iso(datetime(2026, 12, 4, 20, 59, 59, tzinfo=UTC))
    outside = utc_now_iso(datetime(2026, 12, 4, 21, 0, 0, tzinfo=UTC))
    assert utc_now_iso(start) <= inside < utc_now_iso(end)
    assert not outside < utc_now_iso(end)


def test_parse_db_time_roundtrip():
    dt = datetime(2026, 12, 4, 20, 30, tzinfo=UTC)
    assert parse_db_time(utc_now_iso(dt)) == dt


@pytest.mark.parametrize(
    ("text", "expected"),
    [("9:00", time(9, 0)), ("09:00", time(9, 0)), (" 23:59 ", time(23, 59)), ("0:05", time(0, 5))],
)
def test_parse_time(text, expected):
    assert parse_time(text) == expected


@pytest.mark.parametrize("text", ["24:00", "12:60", "9", "9:0", "09.00", "9:00:00", "", "abc"])
def test_parse_time_invalid(text):
    with pytest.raises(ValueError):
        parse_time(text)


def test_parse_date():
    assert parse_date("01.12.2026") == date(2026, 12, 1)
    assert parse_date(" 29.02.2028 ") == date(2028, 2, 29)


@pytest.mark.parametrize("text", ["1.12.2026", "31.02.2026", "2026-12-01", "01.13.2026", "", "x"])
def test_parse_date_invalid(text):
    with pytest.raises(ValueError):
        parse_date(text)


def test_formatting():
    assert format_time(time(9, 5)) == "09:05"
    assert format_date(date(2026, 12, 4)) == "04.12.2026"
    assert format_dt_msk(datetime(2026, 12, 4, 20, 30, tzinfo=UTC)) == "04.12.2026 23:30"
