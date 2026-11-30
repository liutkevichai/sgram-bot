"""Навигация по разделам меню (callback-кнопки)."""

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import texts
from bot.config import Settings
from bot.keyboards import MenuCallback, Section, back_kb, main_menu_kb, review_gift_kb

router = Router(name="menu")


def render_section(section: Section, settings: Settings) -> tuple[str, InlineKeyboardMarkup]:
    """Текст и клавиатура раздела меню."""
    match section:
        case Section.MAIN:
            return texts.MAIN_MENU, main_menu_kb(settings.manager_url, settings.channel_url)
        case Section.GUIDES:
            return texts.GUIDES + texts.SECTION_EMPTY, back_kb()
        case Section.INSTRUCTIONS:
            return texts.INSTRUCTIONS + texts.SECTION_EMPTY, back_kb()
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
async def on_menu(callback: CallbackQuery, callback_data: MenuCallback, settings: Settings) -> None:
    # Сразу убираем «часики» на кнопке, даже если дальше что-то пойдёт не так.
    await callback.answer()
    text, markup = render_section(callback_data.section, settings)
    await show(callback, text, markup)
