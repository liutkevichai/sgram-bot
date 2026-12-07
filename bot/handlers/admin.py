"""Админ-команды. Работают только для админов из ADMIN_IDS.

Для остальных пользователей фильтр роутера не пропускает сообщение, и на него
отвечает fallback, как на любое непонятное сообщение.
"""

from aiogram import Router

from bot.filters import IsAdmin

router = Router(name="admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())
