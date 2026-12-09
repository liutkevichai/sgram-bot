"""Московское время для админ-функций.

Всё, что видит и вводит админ, — по Москве; в БД время хранится в UTC (ISO 8601).
Московский день переводится в полуоткрытый диапазон UTC [начало, конец), по которому
удобно фильтровать строки БД: `first_seen >= начало AND first_seen < конец`.
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")

_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")
_DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")


def now_utc() -> datetime:
    return datetime.now(UTC)


def today_msk(now: datetime | None = None) -> date:
    """Сегодняшняя дата по Москве (`now` — любой момент с часовым поясом, по умолчанию сейчас)."""
    return (now or now_utc()).astimezone(MSK).date()


def to_msk(dt: datetime) -> datetime:
    """Момент времени (с часовым поясом) — в московское время."""
    return dt.astimezone(MSK)


def parse_db_time(value: str) -> datetime:
    """Строка времени из БД (ISO 8601) — в datetime с часовым поясом UTC."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def msk_days_to_utc(first_day: date, last_day: date | None = None) -> tuple[datetime, datetime]:
    """Московские дни с `first_day` по `last_day` включительно — диапазон UTC [начало, конец).

    Без `last_day` — один день. Пример: 04.12.2026 по Москве =
    [03.12.2026 21:00 UTC, 04.12.2026 21:00 UTC).
    """
    last_day = last_day or first_day
    start = datetime.combine(first_day, time(0, 0), tzinfo=MSK)
    end = datetime.combine(last_day + timedelta(days=1), time(0, 0), tzinfo=MSK)
    return start.astimezone(UTC), end.astimezone(UTC)


def parse_time(text: str) -> time:
    """`ЧЧ:ММ` или `Ч:ММ` (например `9:00`, `09:00`, `23:59`). Неверный ввод — ValueError."""
    m = _TIME_RE.fullmatch(text.strip())
    if not m:
        raise ValueError(f"неверное время: {text!r}")
    return time(int(m[1]), int(m[2]))  # часы > 23 или минуты > 59 — ValueError


def parse_date(text: str) -> date:
    """`ДД.ММ.ГГГГ` (например `01.12.2026`). Неверный ввод — ValueError."""
    m = _DATE_RE.fullmatch(text.strip())
    if not m:
        raise ValueError(f"неверная дата: {text!r}")
    return date(int(m[3]), int(m[2]), int(m[1]))  # 31.02.2026 — ValueError


def format_time(t: time) -> str:
    """`ЧЧ:ММ`: 09:00."""
    return t.strftime("%H:%M")


def format_date(d: date) -> str:
    """`ДД.ММ.ГГГГ`: 04.12.2026."""
    return d.strftime("%d.%m.%Y")


def format_dt_msk(dt: datetime) -> str:
    """Момент времени — `ДД.ММ.ГГГГ ЧЧ:ММ` по Москве."""
    return to_msk(dt).strftime("%d.%m.%Y %H:%M")


def format_day_time_msk(dt: datetime) -> str:
    """Коротко, без года, по Москве: `04.12 в 08:55`."""
    return to_msk(dt).strftime("%d.%m в %H:%M")


def format_day_msk(dt: datetime) -> str:
    """Только день и месяц по Москве: `03.12`."""
    return to_msk(dt).strftime("%d.%m")
