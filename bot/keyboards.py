"""Inline-клавиатуры и CallbackData-фабрики."""

from enum import StrEnum

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import texts


class Section(StrEnum):
    """Разделы меню, открываемые callback-кнопками.

    Значения короткие: лимит callback_data — 64 байта.
    """

    MAIN = "main"
    GUIDES = "guides"
    INSTRUCTIONS = "instr"
    REVIEW_GIFT = "review"


class MenuCallback(CallbackData, prefix="menu"):
    """Переход в раздел меню. В callback_data выглядит как `menu:guides`."""

    section: Section


def _section_button(text: str, section: Section) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=MenuCallback(section=section).pack())


def back_button() -> InlineKeyboardButton:
    return _section_button(texts.BTN_BACK, Section.MAIN)


def main_menu_kb(manager_url: str, channel_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_SUPPORT, url=manager_url)],
            [_section_button(texts.BTN_GUIDES, Section.GUIDES)],
            [_section_button(texts.BTN_INSTRUCTIONS, Section.INSTRUCTIONS)],
            [_section_button(texts.BTN_REVIEW_GIFT, Section.REVIEW_GIFT)],
            [InlineKeyboardButton(text=texts.BTN_CHANNEL, url=channel_url)],
        ]
    )


def back_kb() -> InlineKeyboardMarkup:
    """Подменю без своих кнопок — только «Назад»."""
    return InlineKeyboardMarkup(inline_keyboard=[[back_button()]])


def review_gift_kb(manager_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_WRITE_MANAGER, url=manager_url)],
            [back_button()],
        ]
    )
