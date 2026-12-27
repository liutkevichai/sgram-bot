import csv
import io
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

from aiogram.types import BufferedInputFile, Chat, Message, User

from bot import texts
from bot.db import Database, UserRow
from bot.handlers.admin import cmd_csv
from bot.services.export import build_users_csv, csv_file_name

USERS = [
    # Пришёл в 23:30 МСК 04.12 (20:30 UTC), рассылка доставлена, «Продолжить» не нажимал.
    UserRow(1, "masha", "2026-12-04T20:30:00+00:00", 1, "2026-12-14T09:00:00+00:00", None, None),
    # Без username, рассылка не дошла — заблокировал бота; открыл раздел подарка
    # в 23:10 МСК 05.12 (20:10 UTC).
    UserRow(
        2,
        None,
        "2026-12-05T06:00:00+00:00",
        0,
        None,
        "2026-12-15T09:00:05+00:00",
        "2026-12-05T20:10:00+00:00",
    ),
]


def parse(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter=";"))


def test_csv_starts_with_bom():
    assert build_users_csv(USERS).startswith(b"\xef\xbb\xbf")


def test_csv_is_utf8_with_cyrillic_headers():
    data = build_users_csv(USERS)
    assert "Первый контакт (МСК)".encode() in data  # кириллица в UTF-8, не cp1251


def test_csv_rows_and_separator():
    rows = parse(build_users_csv(USERS))
    assert rows[0] == list(texts.CSV_HEADERS)
    assert rows[0][-1] == "Нажал «Продолжить» в разделе подарка (МСК)"
    assert rows[1] == ["1", "masha", "04.12.2026 23:30", "да", "14.12.2026 12:00", "", ""]
    assert rows[2] == [
        "2",
        "",
        "05.12.2026 09:00",
        "нет",
        "",
        "15.12.2026 12:00",
        "05.12.2026 23:10",
    ]
    assert build_users_csv(USERS).decode("utf-8-sig").splitlines()[1].count(";") == 6


def test_empty_csv_has_headers_only():
    assert parse(build_users_csv([])) == [list(texts.CSV_HEADERS)]


def test_csv_file_name():
    assert csv_file_name(date(2026, 12, 4)) == "users_2026-12-04.csv"


async def test_all_users_sorted_by_first_contact(tmp_path):
    db = await Database.connect(tmp_path / "bot.db")
    try:
        await db.add_user(20, "late", now=datetime(2026, 12, 5, tzinfo=UTC))
        await db.add_user(10, "early", now=datetime(2026, 12, 4, tzinfo=UTC))
        users = await db.all_users()
    finally:
        await db.close()
    assert [u.user_id for u in users] == [10, 20]
    assert users[0] == UserRow(10, "early", "2026-12-04T00:00:00+00:00", 0, None, None, None)


async def test_csv_command_sends_file(tmp_path):
    db = await Database.connect(tmp_path / "bot.db")
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=111, type="private"),
        from_user=User(id=111, is_bot=False, first_name="Админ"),
        text="/csv",
    )
    try:
        await db.add_user(1, "masha")
        with patch.object(Message, "answer_document", AsyncMock()) as send:
            await cmd_csv(message, db)
    finally:
        await db.close()
    document = send.await_args.args[0]
    assert isinstance(document, BufferedInputFile)
    assert document.filename.startswith("users_") and document.filename.endswith(".csv")
    assert parse(document.data)[1][1] == "masha"
    assert send.await_args.kwargs["caption"] == texts.CSV_CAPTION.format(count=1)
