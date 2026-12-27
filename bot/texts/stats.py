"""Статистика: /stat и ежедневный отчёт."""

# Ответ на /stat (и ежедневный отчёт). Подстановки {…} заполняет bot/services/stats.py.
STAT = (
    "📊 <b>Статистика бота</b>\n\n"
    "<b>Всего</b>\n"
    "Пользователей: {total_users}\n"
    "Отправлено рассылок: {total_broadcasts}\n\n"
    "<b>За 30 дней</b> ({month_first} – {month_last})\n"
    "Новых пользователей: {month_users}\n"
    "Рассылок: {month_broadcasts}\n\n"
    "<b>За 7 дней</b> ({week_first} – {week_last})\n"
    "Новых пользователей: {week_users}\n"
    "Рассылок: {week_broadcasts}\n\n"
    "<b>За вчера</b> ({yesterday})\n"
    "Новых пользователей: {yesterday_users}\n"
    "Рассылок: {yesterday_broadcasts}"
)
# Ответ на /stat ДД.ММ.ГГГГ: всё считается на конец указанной даты.
STAT_DAY = (
    "📊 <b>Статистика бота на {date}</b>\n\n"
    "<b>Всего на {date}</b>\n"
    "Пользователей: {total_users}\n"
    "Отправлено рассылок: {total_broadcasts}\n\n"
    "<b>За 30 дней</b> ({month_first} – {month_last})\n"
    "Новых пользователей: {month_users}\n"
    "Рассылок: {month_broadcasts}\n\n"
    "<b>За 7 дней</b> ({week_first} – {week_last})\n"
    "Новых пользователей: {week_users}\n"
    "Рассылок: {week_broadcasts}\n\n"
    "<b>За {date}</b>\n"
    "Новых пользователей: {day_users}\n"
    "Рассылок: {day_broadcasts}"
)
# /stat с неверной датой
STAT_BAD_DATE = (
    "⚠️ Не получилось разобрать дату: такой даты нет или формат неверный.\n\n"
    "Напишите дату в формате ДД.ММ.ГГГГ, например: <code>/stat 01.12.2026</code>"
)
