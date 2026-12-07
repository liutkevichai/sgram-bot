"""Проверка, что окружение собрано: пакет бота и зависимости импортируются."""

import sys


def test_python_version():
    assert sys.version_info[:2] == (3, 14)


def test_imports():
    import aiogram
    import aiosqlite
    import dotenv

    import bot

    assert aiogram.__version__.startswith("3.")
    assert aiosqlite and dotenv and bot


def test_moscow_timezone_available():
    """Без базы часовых поясов (пакет tzdata) Europe/Moscow не найдётся, особенно на Windows."""
    from zoneinfo import ZoneInfo

    assert ZoneInfo("Europe/Moscow")
