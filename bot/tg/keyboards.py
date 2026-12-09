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


class MenuCallback(CallbackData, prefix="menu"):
    """Переход в раздел меню. В callback_data выглядит как `menu:guides`."""

    section: Section


class PdfCallback(CallbackData, prefix="pdf"):
    """Запрос PDF из каталога. В callback_data выглядит как `pdf:3f2a9c0d1e7b`."""

    key: str


class LoginAction(StrEnum):
    """Кнопки диалога подключения аккаунта менеджера."""

    SHOW_QR = "qr"
    CANCEL = "cancel"


class ManagerLoginCallback(CallbackData, prefix="mlogin"):
    """Кнопка диалога /manager_login. В callback_data выглядит как `mlogin:qr`."""

    action: LoginAction


def manager_login_kb() -> InlineKeyboardMarkup:
    """Под инструкцией /manager_login: «Показать QR-код» и «Отмена»."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=texts.BTN_SHOW_QR,
                    callback_data=ManagerLoginCallback(action=LoginAction.SHOW_QR).pack(),
                ),
                InlineKeyboardButton(
                    text=texts.BTN_CANCEL,
                    callback_data=ManagerLoginCallback(action=LoginAction.CANCEL).pack(),
                ),
            ]
        ]
    )


def manager_cancel_kb() -> InlineKeyboardMarkup:
    """Под QR-кодом: только «Отмена»."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=texts.BTN_CANCEL,
                    callback_data=ManagerLoginCallback(action=LoginAction.CANCEL).pack(),
                )
            ]
        ]
    )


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


def review_gift_kb(manager_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=texts.BTN_WRITE_MANAGER, url=manager_url)],
            [back_button()],
        ]
    )
