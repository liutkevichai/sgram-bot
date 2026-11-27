"""Загрузка и проверка настроек из переменных окружения (.env)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REQUIRED_VARS = ("BOT_TOKEN", "MANAGER_URL", "CHANNEL_URL", "PDF_DIR", "DB_PATH")


class ConfigError(Exception):
    """Настройки отсутствуют или заданы неверно."""


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    manager_url: str
    channel_url: str
    pdf_dir: Path
    db_path: Path
    admin_ids: frozenset[int]


def parse_admin_ids(raw: str) -> frozenset[int]:
    """Разбирает список Telegram id через запятую: "123, 456" -> {123, 456}.

    Пустая строка — админов нет. Нечисловое значение — ConfigError.
    """
    ids = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdecimal():
            raise ConfigError(
                f"ADMIN_IDS должна содержать числовые Telegram id через запятую, "
                f"например 123456789,987654321; неверное значение: {part!r}"
            )
        ids.add(int(part))
    return frozenset(ids)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Читает настройки из `env` (по умолчанию — из .env и окружения процесса).

    Если обязательных переменных нет, бросает ConfigError со списком всех недостающих.
    """
    if env is None:
        # Переменные, уже заданные в окружении (например, Docker env_file), не перезаписываются.
        load_dotenv(encoding="utf-8")
        env = os.environ

    values = {name: env.get(name, "").strip() for name in REQUIRED_VARS}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(
            "Не заданы обязательные переменные окружения: "
            + ", ".join(missing)
            + ". Заполните их в файле .env (образец — .env.example)."
        )

    for name in ("MANAGER_URL", "CHANNEL_URL"):
        if not values[name].startswith(("https://", "http://", "tg://")):
            raise ConfigError(
                f"{name} должна быть ссылкой (https://... или tg://...), сейчас: {values[name]!r}"
            )

    return Settings(
        bot_token=values["BOT_TOKEN"],
        manager_url=values["MANAGER_URL"],
        channel_url=values["CHANNEL_URL"],
        pdf_dir=Path(values["PDF_DIR"]),
        db_path=Path(values["DB_PATH"]),
        admin_ids=parse_admin_ids(env.get("ADMIN_IDS", "")),
    )
