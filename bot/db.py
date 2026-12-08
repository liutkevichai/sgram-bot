"""Работа с SQLite: подключение, миграции, пользователи, кеш PDF, настройки админов."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import aiosqlite

logger = logging.getLogger(__name__)

# Миграции схемы по порядку. Номер версии БД (PRAGMA user_version) = число применённых.
# Уже выпущенные миграции не меняются — изменения схемы добавляются новым элементом в конец.
MIGRATIONS: tuple[str, ...] = (
    # 1: пользователи и кеш file_id для PDF
    """
    CREATE TABLE users (
        user_id        INTEGER PRIMARY KEY,
        username       TEXT NULL,
        first_seen     TEXT NOT NULL,
        broadcast_sent      INTEGER NOT NULL DEFAULT 0,
        broadcast_at        TEXT NULL,
        broadcast_failed_at TEXT NULL
    );
    CREATE INDEX idx_users_first_seen ON users (first_seen);

    CREATE TABLE pdf_files (
        file_name  TEXT PRIMARY KEY,
        file_id    TEXT NOT NULL,
        file_size  INTEGER NOT NULL,
        file_mtime REAL NOT NULL
    );
    """,
    # 2: настройки админов (ежедневный отчёт) и служебные значения «ключ → значение»
    """
    CREATE TABLE admin_settings (
        admin_id             INTEGER PRIMARY KEY,
        daily_stat_time      TEXT NULL,
        daily_stat_last_date TEXT NULL
    );

    CREATE TABLE state (
        key   TEXT PRIMARY KEY,
        value TEXT NULL
    );
    """,
)


def utc_now_iso(now: datetime | None = None) -> str:
    """Время в UTC в формате ISO 8601 с точностью до секунд: 2026-11-27T10:15:00+00:00."""
    now = now or datetime.now(UTC)
    return now.astimezone(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class UserRow:
    """Строка таблицы users как есть: время — строки ISO 8601 в UTC."""

    user_id: int
    username: str | None
    first_seen: str
    broadcast_sent: int
    broadcast_at: str | None
    broadcast_failed_at: str | None


@dataclass(frozen=True, slots=True)
class DailyStatSetting:
    """Настройка ежедневного отчёта админа.

    `time` — `ЧЧ:ММ` по Москве, None — отчёт выключен; `last_date` — московская дата
    последнего отчёта в формате ISO (`2026-12-08`), None — ещё не отправлялся.
    """

    admin_id: int
    time: str | None
    last_date: str | None


@dataclass(frozen=True, slots=True)
class CachedPdf:
    file_id: str
    file_size: int
    file_mtime: float


class Database:
    """Одно соединение с БД на всё время работы бота."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn

    @classmethod
    async def connect(cls, path: Path | str) -> Self:
        """Открывает БД (создаёт файл и папку при необходимости) и применяет миграции."""
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path)
        db = cls(conn)
        try:
            await db._migrate()
        except BaseException:
            await conn.close()
            raise
        return db

    async def close(self) -> None:
        await self._conn.close()

    async def schema_version(self) -> int:
        async with self._conn.execute("PRAGMA user_version") as cur:
            row = await cur.fetchone()
        return row[0]

    async def _migrate(self) -> None:
        current = await self.schema_version()
        target = len(MIGRATIONS)
        if current > target:
            raise RuntimeError(
                f"Версия БД ({current}) новее, чем знает этот код ({target}). "
                "Обновите бота или проверьте путь DB_PATH."
            )
        for version in range(current + 1, target + 1):
            # Миграция и смена версии — в одной транзакции: при ошибке БД остаётся как была.
            await self._conn.executescript(
                f"BEGIN;\n{MIGRATIONS[version - 1]}\nPRAGMA user_version = {version};\nCOMMIT;"
            )
            logger.info("БД: применена миграция %d", version)

    # --- Пользователи ---

    async def add_user(
        self, user_id: int, username: str | None, now: datetime | None = None
    ) -> bool:
        """Сохраняет первый контакт пользователя. Существующую запись не меняет.

        Возвращает True, если пользователь новый.
        """
        cur = await self._conn.execute(
            "INSERT OR IGNORE INTO users (user_id, username, first_seen) VALUES (?, ?, ?)",
            (user_id, username, utc_now_iso(now)),
        )
        await self._conn.commit()
        return cur.rowcount == 1

    async def all_users(self) -> list[UserRow]:
        """Вся таблица users по порядку первого контакта (для выгрузки /csv)."""
        async with self._conn.execute(
            "SELECT user_id, username, first_seen, broadcast_sent, broadcast_at, "
            "broadcast_failed_at FROM users ORDER BY first_seen, user_id"
        ) as cur:
            rows = await cur.fetchall()
        return [UserRow(*row) for row in rows]

    # --- Статистика ---
    # Границы — полуоткрытый диапазон UTC [start, end); None — без ограничения с этой стороны.
    # Время в БД — строки ISO 8601 одного формата (utc_now_iso), поэтому их можно
    # сравнивать как строки: порядок строк совпадает с порядком времени.

    async def count_users(self, start: datetime | None = None, end: datetime | None = None) -> int:
        """Пользователи, впервые пришедшие в бота в диапазоне времени (по first_seen)."""
        return await self._count_in_range("first_seen", "1", start, end)

    async def count_broadcasts(
        self, start: datetime | None = None, end: datetime | None = None
    ) -> int:
        """Доставленные регулярные рассылки в диапазоне времени (по broadcast_at)."""
        return await self._count_in_range("broadcast_at", "broadcast_sent = 1", start, end)

    async def _count_in_range(
        self, column: str, condition: str, start: datetime | None, end: datetime | None
    ) -> int:
        # column и condition — только константы из кода выше, не пользовательский ввод.
        sql = f"SELECT COUNT(*) FROM users WHERE {condition}"
        params: list[str] = []
        if start is not None:
            sql += f" AND {column} >= ?"
            params.append(utc_now_iso(start))
        if end is not None:
            sql += f" AND {column} < ?"
            params.append(utc_now_iso(end))
        async with self._conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        return row[0]

    # --- Ежедневный отчёт админам ---

    async def get_daily_stat(self, admin_id: int) -> DailyStatSetting | None:
        async with self._conn.execute(
            "SELECT admin_id, daily_stat_time, daily_stat_last_date "
            "FROM admin_settings WHERE admin_id = ?",
            (admin_id,),
        ) as cur:
            row = await cur.fetchone()
        return DailyStatSetting(*row) if row else None

    async def set_daily_stat(
        self, admin_id: int, time: str | None, sent_date: str | None = None
    ) -> None:
        """Сохраняет время отчёта (None — выключить).

        `sent_date` — считать отчёт за эту дату уже отправленным; None — дату последнего
        отчёта не трогать. Время и дата меняются вместе, одним запросом.
        """
        await self._conn.execute(
            "INSERT INTO admin_settings (admin_id, daily_stat_time, daily_stat_last_date) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT (admin_id) DO UPDATE SET "
            "daily_stat_time = excluded.daily_stat_time, "
            "daily_stat_last_date = COALESCE(excluded.daily_stat_last_date, daily_stat_last_date)",
            (admin_id, time, sent_date),
        )
        await self._conn.commit()

    async def daily_stat_subscribers(self) -> list[DailyStatSetting]:
        """Все админы с включённым ежедневным отчётом (в том числе удалённые из ADMIN_IDS)."""
        async with self._conn.execute(
            "SELECT admin_id, daily_stat_time, daily_stat_last_date FROM admin_settings "
            "WHERE daily_stat_time IS NOT NULL ORDER BY admin_id"
        ) as cur:
            rows = await cur.fetchall()
        return [DailyStatSetting(*row) for row in rows]

    async def mark_daily_stat_sent(self, admin_id: int, sent_date: str) -> None:
        await self._conn.execute(
            "UPDATE admin_settings SET daily_stat_last_date = ? WHERE admin_id = ?",
            (sent_date, admin_id),
        )
        await self._conn.commit()

    # --- Служебные значения «ключ → значение» (используются с этапа 9) ---

    async def get_state(self, key: str) -> str | None:
        async with self._conn.execute("SELECT value FROM state WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else None

    async def set_state(self, key: str, value: str | None) -> None:
        await self._conn.execute(
            "INSERT INTO state (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self._conn.commit()

    # --- Кеш PDF (используется с этапа 4) ---

    async def get_pdf(self, file_name: str) -> CachedPdf | None:
        async with self._conn.execute(
            "SELECT file_id, file_size, file_mtime FROM pdf_files WHERE file_name = ?",
            (file_name,),
        ) as cur:
            row = await cur.fetchone()
        return CachedPdf(*row) if row else None

    async def save_pdf(
        self, file_name: str, file_id: str, file_size: int, file_mtime: float
    ) -> None:
        """Сохраняет или обновляет file_id файла вместе с его размером и датой изменения."""
        await self._conn.execute(
            "INSERT INTO pdf_files (file_name, file_id, file_size, file_mtime) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT (file_name) DO UPDATE SET "
            "file_id = excluded.file_id, file_size = excluded.file_size, "
            "file_mtime = excluded.file_mtime",
            (file_name, file_id, file_size, file_mtime),
        )
        await self._conn.commit()
