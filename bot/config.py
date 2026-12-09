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
    # Доступ к Client API Telegram для входа в аккаунт менеджера (этап 9). Необязательные:
    # без них бот работает, но не может исключать контакты менеджера из рассылок.
    manager_api_id: int | None = None
    manager_api_hash: str | None = None

    @property
    def manager_configured(self) -> bool:
        """Заданы ли MANAGER_API_ID и MANAGER_API_HASH (можно подключать аккаунт менеджера)."""
        return self.manager_api_id is not None and self.manager_api_hash is not None

    @property
    def manager_session_path(self) -> Path:
        """Файл сессии Telethon — рядом с БД (папка data/, монтируется в контейнер)."""
        return self.db_path.parent / "manager.session"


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

    api_id, api_hash = parse_manager_api(
        env.get("MANAGER_API_ID", "").strip(), env.get("MANAGER_API_HASH", "").strip()
    )
    return Settings(
        bot_token=values["BOT_TOKEN"],
        manager_url=values["MANAGER_URL"],
        channel_url=values["CHANNEL_URL"],
        pdf_dir=Path(values["PDF_DIR"]),
        db_path=Path(values["DB_PATH"]),
        admin_ids=parse_admin_ids(env.get("ADMIN_IDS", "")),
        manager_api_id=api_id,
        manager_api_hash=api_hash,
    )


def parse_manager_api(raw_id: str, raw_hash: str) -> tuple[int | None, str | None]:
    """MANAGER_API_ID и MANAGER_API_HASH: обе пустые — (None, None), обе заданы — значения.

    `api_id` (число) и `api_hash` (строка) выдаёт Telegram на my.telegram.org: по ним
    Telegram узнаёт «приложение», через которое бот входит в аккаунт менеджера (Client API).
    Задана только одна из двух или api_id не число — ConfigError.
    """
    if not raw_id and not raw_hash:
        return None, None
    if not raw_id or not raw_hash:
        raise ConfigError(
            "MANAGER_API_ID и MANAGER_API_HASH задаются вместе: заполните обе или оставьте "
            "обе пустыми (см. MANAGER_LOGIN.md)"
        )
    if not raw_id.isdecimal():
        raise ConfigError(f"MANAGER_API_ID должна быть числом, сейчас: {raw_id!r}")
    return int(raw_id), raw_hash
