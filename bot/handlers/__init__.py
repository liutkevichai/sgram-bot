"""Роутеры aiogram по разделам бота."""

from aiogram import Router

from bot.handlers import admin, broadcast, fallback, menu, pdf, start


def get_routers() -> list[Router]:
    """Все роутеры в порядке подключения к диспетчеру. fallback — строго последним.

    admin — раньше broadcast: команды (/cancel, /stat…) срабатывают и посреди диалога
    настройки рассылки, а не принимаются за ответ на его вопрос.
    """
    return [
        start.router,
        menu.router,
        pdf.router,
        admin.router,
        broadcast.router,
        fallback.router,
    ]
