"""Команды /start и /menu."""

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot import texts

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(texts.START)


@router.message(Command("menu"))
async def cmd_menu(message: Message) -> None:
    await message.answer(texts.MENU)
