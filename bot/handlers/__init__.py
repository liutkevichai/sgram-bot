"""Роутеры aiogram по разделам бота."""

from aiogram import Router

from bot.handlers import fallback, menu, pdf, start


def get_routers() -> list[Router]:
    """Все роутеры в порядке подключения к диспетчеру. fallback — строго последним."""
    return [start.router, menu.router, pdf.router, fallback.router]
