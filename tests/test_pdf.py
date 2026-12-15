import contextlib
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendDocument
from aiogram.types import FSInputFile

from bot.db import Database
from bot.services import pdf as pdf_module
from bot.services.catalog import PdfItem
from bot.services.pdf import PdfUnavailable, send_pdf

ITEM = PdfItem(key="k", button="Гайд", file="guides/a.pdf", message="<b>Гайд</b>")
CHAT = 42


@pytest.fixture
async def db(tmp_path):
    database = await Database.connect(tmp_path / "bot.db")
    yield database
    await database.close()


@pytest.fixture
def pdf_dir(tmp_path):
    path = tmp_path / "files"
    (path / "guides").mkdir(parents=True)
    (path / "guides" / "a.pdf").write_bytes(b"%PDF-1")
    return path


@pytest.fixture(autouse=True)
def no_chat_action(monkeypatch):
    # Статус «отправляет файл...» шлётся фоновой задачей — в тестах он не нужен.
    monkeypatch.setattr(
        pdf_module.ChatActionSender, "upload_document", lambda **_: contextlib.nullcontext()
    )


def make_bot(*file_ids):
    """Бот, у которого send_document возвращает сообщения с указанными file_id."""
    results = [SimpleNamespace(document=SimpleNamespace(file_id=f)) for f in file_ids]
    return SimpleNamespace(send_document=AsyncMock(side_effect=results))


def sent_document(bot, call=0):
    return bot.send_document.await_args_list[call].args[1]


def bad_request(text):
    return TelegramBadRequest(method=SendDocument(chat_id=CHAT, document="x"), message=text)


async def test_first_send_uploads_and_caches(db, pdf_dir):
    bot = make_bot("FILE1")
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)

    document = sent_document(bot)
    assert isinstance(document, FSInputFile)
    assert document.filename == "a.pdf"
    assert bot.send_document.await_args.kwargs["caption"] == ITEM.message
    cached = await db.get_pdf(ITEM.file)
    stat = (pdf_dir / ITEM.file).stat()
    assert (cached.file_id, cached.file_size, cached.file_mtime) == (
        "FILE1",
        stat.st_size,
        stat.st_mtime,
    )


async def test_second_send_uses_file_id(db, pdf_dir):
    bot = make_bot("FILE1", "FILE1")
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    assert sent_document(bot, 1) == "FILE1"


async def test_replaced_file_uploaded_again(db, pdf_dir):
    bot = make_bot("FILE1", "FILE2")
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)

    path = pdf_dir / ITEM.file
    path.write_bytes(b"%PDF-new-version")
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)

    assert isinstance(sent_document(bot, 1), FSInputFile)
    assert (await db.get_pdf(ITEM.file)).file_id == "FILE2"


async def test_same_size_new_mtime_uploaded_again(db, pdf_dir):
    bot = make_bot("FILE1", "FILE2")
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    path = pdf_dir / ITEM.file
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 10))
    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    assert (await db.get_pdf(ITEM.file)).file_id == "FILE2"


async def test_rejected_file_id_reuploads(db, pdf_dir):
    stat = (pdf_dir / ITEM.file).stat()
    await db.save_pdf(ITEM.file, "STALE", stat.st_size, stat.st_mtime)
    upload = SimpleNamespace(document=SimpleNamespace(file_id="FRESH"))
    bot = SimpleNamespace(
        send_document=AsyncMock(side_effect=[bad_request("wrong file identifier"), upload])
    )

    await send_pdf(bot, CHAT, ITEM, pdf_dir, db)

    assert sent_document(bot, 0) == "STALE"
    assert isinstance(sent_document(bot, 1), FSInputFile)
    assert (await db.get_pdf(ITEM.file)).file_id == "FRESH"


async def test_markup_error_not_retried(db, pdf_dir):
    stat = (pdf_dir / ITEM.file).stat()
    await db.save_pdf(ITEM.file, "FILE1", stat.st_size, stat.st_mtime)
    bot = SimpleNamespace(
        send_document=AsyncMock(side_effect=bad_request("can't parse entities: bad tag"))
    )
    with pytest.raises(TelegramBadRequest):
        await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    assert bot.send_document.await_count == 1


async def test_missing_file(db, tmp_path):
    bot = make_bot()
    with pytest.raises(PdfUnavailable, match="не найден"):
        await send_pdf(bot, CHAT, ITEM, tmp_path, db)
    bot.send_document.assert_not_awaited()


async def test_empty_file(db, pdf_dir):
    (pdf_dir / ITEM.file).write_bytes(b"")
    bot = make_bot()
    with pytest.raises(PdfUnavailable, match="файл пустой"):
        await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    bot.send_document.assert_not_awaited()


async def test_too_big_file(db, pdf_dir, monkeypatch):
    monkeypatch.setattr(pdf_module, "MAX_FILE_SIZE", 3)
    bot = make_bot()
    with pytest.raises(PdfUnavailable, match="50 МБ"):
        await send_pdf(bot, CHAT, ITEM, pdf_dir, db)
    bot.send_document.assert_not_awaited()
