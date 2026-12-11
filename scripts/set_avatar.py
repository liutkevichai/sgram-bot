"""Ставит боту аватарку (фото профиля) через Bot API setMyProfilePhoto.

Запуск из корня проекта:
    python scripts/set_avatar.py путь/к/картинке.jpg

Токен берётся из BOT_TOKEN в .env. Telegram принимает только JPG;
картинку лучше брать квадратную — в профиле она обрезается в круг.
"""

import asyncio
import os
import sys
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile, InputProfilePhotoStatic
from dotenv import load_dotenv


async def set_avatar(token: str, path: Path) -> None:
    async with Bot(token) as bot:
        await bot.set_my_profile_photo(photo=InputProfilePhotoStatic(photo=FSInputFile(path)))
        me = await bot.get_me()
    print(f"Готово: аватарка бота @{me.username} обновлена.")


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("Укажите путь к картинке: python scripts/set_avatar.py лого.jpg")

    path = Path(sys.argv[1])
    if not path.is_file():
        sys.exit(f"Файл не найден: {path}")
    if path.suffix.lower() not in (".jpg", ".jpeg"):
        sys.exit("Telegram принимает аватарку только в формате JPG.")

    load_dotenv(encoding="utf-8")
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        sys.exit("Не задан BOT_TOKEN в .env")

    asyncio.run(set_avatar(token, path))


if __name__ == "__main__":
    main()
