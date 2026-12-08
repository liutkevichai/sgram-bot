"""Команды /start и /menu: показывают главное меню новым сообщением."""

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot import texts
from bot.config import Settings
from bot.tg.keyboards import main_menu_kb

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, settings: Settings) -> None:
    await message.answer(
        texts.START, reply_markup=main_menu_kb(settings.manager_url, settings.channel_url)
    )


@router.message(Command("menu"))
async def cmd_menu(message: Message, settings: Settings) -> None:
    await message.answer(
        texts.MAIN_MENU, reply_markup=main_menu_kb(settings.manager_url, settings.channel_url)
    )
