# Команды sgram-bot

Команды разработчика: выполняются в терминале из папки проекта (`sgram-bot`).
Примеры для Windows PowerShell (терминал VS Code по умолчанию).

Что умеет бот и его команды для админов — в `README.md`, деплой на сервер — в `DEPLOY.md`.

## Виртуальная среда

Виртуальная среда (`.venv`) — отдельная папка с Python и пакетами только для этого проекта.

```powershell
py -3.14 -m venv .venv          # создать среду (один раз)
.\.venv\Scripts\Activate.ps1    # включить среду
deactivate                      # выключить среду
```

- После включения в начале строки терминала появляется `(.venv)`. Все команды ниже рассчитаны на включённую среду.
- Среду нужно включать в каждом новом окне терминала. VS Code обычно делает это сам, если в нём выбран интерпретатор из `.venv` (Ctrl+Shift+P → «Python: Select Interpreter»).
- Если PowerShell пишет, что выполнение сценариев запрещено:
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` (один раз), затем снова включить среду.
- Проверить, что среда включена: `python --version` должен показать `Python 3.14.x`.

## Установка зависимостей

```powershell
pip install -e . --group dev    # для разработки: пакеты бота + ruff и pytest
pip install .                   # только пакеты бота (так ставится на сервере)
pip list                        # что установлено
```

Зависимости и их версии записаны в `pyproject.toml`. После правки этого файла повторите установку.

## Запуск бота локально (с этапа 1)

```powershell
copy .env.example .env          # создать файл настроек (один раз), затем заполнить его
python -m bot                   # запустить бота
```

- Остановить бота: Ctrl+C.
- Для локального запуска используйте токен **тестового** бота. Если одновременно запущены две копии с одним токеном (например, локально и на сервере), Telegram вернёт ошибку `409 Conflict`.
- Чтобы проверить админ-команды, впишите свой Telegram id в `ADMIN_IDS` в `.env`.

## Аватарка бота

```powershell
python scripts\set_avatar.py путь\к\картинке.jpg   # поставить боту фото профиля
```

Токен берётся из `BOT_TOKEN` в `.env`. Telegram принимает только JPG; картинку лучше брать квадратную — в профиле она обрезается в круг.

## Проверка кода

```powershell
ruff check .                    # найти ошибки и нарушения стиля
ruff check . --fix              # исправить то, что можно исправить автоматически
ruff format .                   # отформатировать код
pytest                          # запустить тесты
pytest -v                       # тесты с подробным выводом
```

Перед коммитом: `ruff check .`, `ruff format .`, `pytest`.

Покрытие — какая доля кода выполняется во время тестов:

```powershell
pytest --cov=bot --cov-branch --cov-report=term-missing   # таблица с номерами непокрытых строк
pytest --cov=bot --cov-branch --cov-report=html           # подробный отчёт в папке htmlcov
start htmlcov\index.html                                  # открыть этот отчёт в браузере
```

## Git

```powershell
git status                      # что изменено
git add <файл>                  # добавить файл в коммит
git commit -m "Short message"   # создать коммит (сообщение на английском)
git push                        # отправить на GitHub
git log --oneline               # история коммитов
```

## Docker на сервере (с этапа 6)

Пошаговая установка и обновление на VPS — в `DEPLOY.md`. Основные команды (выполняются на сервере в папке проекта):

```bash
bash scripts/deploy.sh          # обновить бота до версии с GitHub, пересобрать, проверить лог
bash scripts/deploy.sh --force  # то же, даже если на GitHub нет нового кода
docker compose up -d --build    # запустить или обновить бота после изменений
docker compose logs -f          # смотреть логи (выход: Ctrl+C, бот продолжит работать)
docker compose down             # остановить бота
docker compose ps               # проверить, запущен ли контейнер
```

С компьютера (PowerShell, папка проекта) — отправить `files\` (PDF и каталог) на сервер целиком:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\upload-files.ps1
```
