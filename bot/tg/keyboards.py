"""Inline-клавиатуры и CallbackData-фабрики."""

from collections.abc import Sequence
from enum import StrEnum

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import texts
from bot.services.catalog import PdfItem


class Section(StrEnum):
    """Разделы меню, открываемые callback-кнопками.

    Значения короткие: лимит callback_data — 64 байта.
    """

    MAIN = "main"
    GUIDES = "guides"
    INSTRUCTIONS = "instr"
    REVIEW_GIFT = "review"
    # Второй экран раздела подарка, открывается кнопкой «Продолжить».
    REVIEW_GIFT_SEND = "review_send"


class MenuCallback(CallbackData, prefix="menu"):
    """Переход в раздел меню. В callback_data выглядит как `menu:guides`."""

    section: Section


class PdfCallback(CallbackData, prefix="pdf"):
    """Запрос PDF из каталога. В callback_data выглядит как `pdf:3f2a9c0d1e7b`."""

    key: str


class BroadAction(StrEnum):
    """Кнопки диалога настройки рассылки."""

    YES = "yes"
    NO = "no"
    SAVE = "save"
    CANCEL = "cancel"
    # Разовая рассылка уже запланирована: заменить её новой или отменить.
    REPLACE = "replace"
    DROP = "drop"


class BroadCallback(CallbackData, prefix="broad"):
    """Кнопка диалога настройки рассылки. В callback_data выглядит как `broad:save`."""

    action: BroadAction


def _section_button(text: str, section: Section) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=MenuCallback(section=section).pack())


def back_button(section: Section = Section.MAIN) -> InlineKeyboardButton:
    return _section_button(texts.BTN_BACK, section)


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


def pdf_list_kb(items: Sequence[PdfItem]) -> InlineKeyboardMarkup:
    """Подменю гайдов или инструкций: по кнопке на файл и «Назад»."""
    rows = [
        [InlineKeyboardButton(text=item.button, callback_data=PdfCallback(key=item.key).pack())]
        for item in items
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [back_button()]])


def to_main_menu_kb() -> InlineKeyboardMarkup:
    """Кнопка под сообщением с PDF."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[_section_button(texts.BTN_TO_MAIN, Section.MAIN)]]
    )


def review_gift_kb() -> InlineKeyboardMarkup:
    """Инструкция, как получить подарок за отзыв."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_section_button(texts.BTN_CONTINUE, Section.REVIEW_GIFT_SEND)],
            [back_button()],
        ]
    )


def review_gift_send_kb(manager_url: str) -> InlineKeyboardMarkup:
    """Второй экран раздела подарка: чат с менеджером и «Назад» к инструкции."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_WRITE_MANAGER, url=manager_url)],
            [back_button(Section.REVIEW_GIFT)],
        ]
    )


def broadcast_kb(manager_url: str) -> InlineKeyboardMarkup:
    """Кнопка под каждым сообщением рассылки."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=texts.BTN_BROADCAST_MANAGER, url=manager_url)]]
    )


def _broad_button(text: str, action: BroadAction) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=BroadCallback(action=action).pack())


def broad_cancel_kb() -> InlineKeyboardMarkup:
    """Вопрос диалога рассылки с вводом текстом — только «Отмена»."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[_broad_button(texts.BTN_CANCEL, BroadAction.CANCEL)]]
    )


def broad_yes_no_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _broad_button(texts.BTN_YES, BroadAction.YES),
                _broad_button(texts.BTN_NO, BroadAction.NO),
            ],
            [_broad_button(texts.BTN_CANCEL, BroadAction.CANCEL)],
        ]
    )


def once_existing_kb() -> InlineKeyboardMarkup:
    """/broad_once, когда разовая рассылка уже запланирована."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_broad_button(texts.BTN_ONCE_REPLACE, BroadAction.REPLACE)],
            [_broad_button(texts.BTN_ONCE_DROP, BroadAction.DROP)],
            [_broad_button(texts.BTN_ONCE_KEEP, BroadAction.CANCEL)],
        ]
    )


def broad_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _broad_button(texts.BTN_SAVE, BroadAction.SAVE),
                _broad_button(texts.BTN_CANCEL, BroadAction.CANCEL),
            ]
        ]
    )
