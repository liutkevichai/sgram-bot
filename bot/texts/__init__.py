"""Все тексты сообщений и подписи кнопок, разложенные по разделам бота.

Разметка — HTML (parse_mode="HTML"): символы <, > и & в тексте пишите как &lt; &gt; &amp;.

Файлы:
  menu.py            приветствие, главное меню, разделы, навигация (то, что видят покупатели)
  pdf.py             ошибки выдачи PDF (сами сообщения к файлам — в catalog.toml)
  commands.py        описания команд в меню Telegram
  admin.py           /admin, /stat_daily, /cancel
  stats.py           /stat и ежедневный отчёт
  export.py          /csv
  dialog.py          общее для диалогов рассылок: кнопки, ответы, проверка сообщения
  broadcast.py       регулярная рассылка (/broad...)
  broadcast_once.py  разовая рассылка (/broad_once...)

В коде тексты берутся как раньше: `from bot import texts`, `texts.START`. Имена во всех
файлах должны быть разными — это проверяет тест tests/test_texts.py.
"""

from bot.texts.admin import *  # noqa: F403
from bot.texts.broadcast import *  # noqa: F403
from bot.texts.broadcast_once import *  # noqa: F403
from bot.texts.commands import *  # noqa: F403
from bot.texts.dialog import *  # noqa: F403
from bot.texts.export import *  # noqa: F403
from bot.texts.menu import *  # noqa: F403
from bot.texts.pdf import *  # noqa: F403
from bot.texts.stats import *  # noqa: F403
