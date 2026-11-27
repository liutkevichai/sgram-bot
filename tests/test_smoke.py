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
