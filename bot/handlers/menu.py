"""Навигация по разделам меню (callback-кнопки)."""

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import texts
from bot.config import Settings
from bot.services.catalog import Catalog, PdfItem
from bot.tg.keyboards import MenuCallback, Section, main_menu_kb, pdf_list_kb, review_gift_kb

router = Router(name="menu")


def _pdf_section(title: str, items: tuple[PdfItem, ...]) -> tuple[str, InlineKeyboardMarkup]:
    return (title if items else title + texts.SECTION_EMPTY), pdf_list_kb(items)


def render_section(
    section: Section, settings: Settings, catalog: Catalog
) -> tuple[str, InlineKeyboardMarkup]:
    """Текст и клавиатура раздела меню."""
    match section:
        case Section.MAIN:
            return texts.MAIN_MENU, main_menu_kb(settings.manager_url, settings.channel_url)
        case Section.GUIDES:
            return _pdf_section(texts.GUIDES, catalog.guides)
        case Section.INSTRUCTIONS:
            return _pdf_section(texts.INSTRUCTIONS, catalog.instructions)
        case Section.REVIEW_GIFT:
            return texts.REVIEW_GIFT, review_gift_kb(settings.manager_url)


async def show(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    """Показывает раздел на месте текущего сообщения.

    Если отредактировать нельзя (сообщение с файлом или старше 48 часов) — шлёт новое.
    """
    message = callback.message
    if isinstance(message, Message) and message.text is not None:
        try:
            await message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as e:
            # Двойное нажатие на ту же кнопку — содержимое не изменилось, это не ошибка.
            if "message is not modified" not in str(e):
                raise
        return
    await callback.bot.send_message(callback.from_user.id, text, reply_markup=markup)


@router.callback_query(MenuCallback.filter())
async def on_menu(
    callback: CallbackQuery, callback_data: MenuCallback, settings: Settings, catalog: Catalog
) -> None:
    # Сразу убираем «часики» на кнопке, даже если дальше что-то пойдёт не так.
    await callback.answer()
    text, markup = render_section(callback_data.section, settings, catalog)
    await show(callback, text, markup)
