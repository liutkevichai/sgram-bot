"""Выгрузка таблицы пользователей в CSV для Excel (/csv).

- UTF-8 с BOM (служебная метка в начале файла): по ней Excel понимает, что файл
  в UTF-8, и правильно показывает кириллицу. Без неё Excel открывает файл в cp1251.
- Разделитель `;` — его ожидает Excel с русскими региональными настройками.
- Даты — по Москве, `ДД.ММ.ГГГГ ЧЧ:ММ`.
- Файл собирается в памяти, на диск не пишется.
"""

import csv
import io
from datetime import date

from bot import texts
from bot.db import UserRow
from bot.timeutil import format_dt_msk, parse_db_time


def _msk(value: str | None) -> str:
    return format_dt_msk(parse_db_time(value)) if value else ""


def build_users_csv(users: list[UserRow]) -> bytes:
    """Содержимое CSV-файла: заголовки и по строке на пользователя."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(texts.CSV_HEADERS)
    for u in users:
        writer.writerow(
            (
                u.user_id,
                u.username or "",
                _msk(u.first_seen),
                texts.CSV_YES if u.broadcast_sent else texts.CSV_NO,
                _msk(u.broadcast_at),
                _msk(u.broadcast_failed_at),
                _msk(u.review_gift_at),
            )
        )
    # utf-8-sig — UTF-8 с BOM в начале.
    return buf.getvalue().encode("utf-8-sig")


def csv_file_name(today: date) -> str:
    """Имя файла с московской датой выгрузки: users_2026-12-04.csv."""
    return f"users_{today.isoformat()}.csv"
