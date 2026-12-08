from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot import texts
from bot.handlers.pdf import on_pdf
from bot.services.catalog import Catalog, PdfItem
from bot.services.pdf import PdfUnavailable
from bot.tg.keyboards import PdfCallback

ITEM = PdfItem(key="g1", button="Гайд", file="guides/a.pdf", message="m")
CATALOG = Catalog(guides=(ITEM,))
SETTINGS = SimpleNamespace(pdf_dir="files")


def make_callback():
    return SimpleNamespace(answer=AsyncMock(), from_user=SimpleNamespace(id=42))


def make_bot():
    return SimpleNamespace(send_message=AsyncMock())


async def call(key, send_pdf):
    callback, bot = make_callback(), make_bot()
    with patch("bot.handlers.pdf.send_pdf", send_pdf):
        await on_pdf(callback, PdfCallback(key=key), bot, CATALOG, SETTINGS, db=None)
    return callback, bot


async def test_sends_pdf():
    send_pdf = AsyncMock()
    callback, bot = await call("g1", send_pdf)
    callback.answer.assert_awaited_once_with()
    assert send_pdf.await_args.args[2] == ITEM
    bot.send_message.assert_not_awaited()


async def test_unknown_key_shows_alert():
    send_pdf = AsyncMock()
    callback, _ = await call("old", send_pdf)
    callback.answer.assert_awaited_once_with(texts.PDF_OUTDATED, show_alert=True)
    send_pdf.assert_not_awaited()


async def test_failure_tells_user():
    callback, bot = await call("g1", AsyncMock(side_effect=PdfUnavailable("нет файла")))
    callback.answer.assert_awaited_once()
    assert bot.send_message.await_args.args == (42, texts.PDF_UNAVAILABLE)


async def test_unexpected_error_tells_user():
    _, bot = await call("g1", AsyncMock(side_effect=RuntimeError("сеть")))
    assert bot.send_message.await_args.args == (42, texts.PDF_UNAVAILABLE)
