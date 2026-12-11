"""Роутеры aiogram по разделам бота."""

from aiogram import Router

from bot.handlers import admin, broadcast, broadcast_once, fallback, menu, pdf, start


def get_routers() -> list[Router]:
    """Все роутеры в порядке подключения к диспетчеру. fallback — строго последним.

    admin — раньше рассылок: команды (/cancel, /stat…) срабатывают и посреди диалога
    настройки рассылки, а не принимаются за ответ на его вопрос. broadcast_once —
    раньше broadcast: тот принимает любые параметры /broad, в том числе «once», и
    отвечает на кнопки из прошлых диалогов.
    """
    return [
        start.router,
        menu.router,
        pdf.router,
        admin.router,
        broadcast_once.router,
        broadcast.router,
        fallback.router,
    ]
