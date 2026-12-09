"""Роутеры aiogram по разделам бота."""

from aiogram import Router

from bot.handlers import admin, fallback, manager, menu, pdf, start


def get_routers() -> list[Router]:
    """Все роутеры в порядке подключения к диспетчеру. fallback — строго последним.

    admin — раньше manager: /cancel и другие админ-команды срабатывают и во время ввода
    пароля менеджера, а не принимаются за пароль.
    """
    return [start.router, menu.router, pdf.router, admin.router, manager.router, fallback.router]
