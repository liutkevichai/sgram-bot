"""Команды /start и /menu: показывают главное меню новым сообщением."""

from aiogram import Bot, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot import texts
from bot.config import Settings
from bot.tg.commands import show_admin_commands
from bot.tg.keyboards import main_menu_kb

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot, settings: Settings) -> None:
    await message.answer(
        texts.START, reply_markup=main_menu_kb(settings.manager_url, settings.channel_url)
    )
    # Админ, впервые написавший боту после его запуска, не получил меню админ-команд
    # (Telegram не даёт настроить меню чата, которого ещё нет). Показываем его сейчас.
    if message.from_user and message.from_user.id in settings.admin_ids:
        await show_admin_commands(bot, message.from_user.id)


@router.message(Command("menu"))
async def cmd_menu(message: Message, settings: Settings) -> None:
    await message.answer(
        texts.MAIN_MENU, reply_markup=main_menu_kb(settings.manager_url, settings.channel_url)
    )
