"""Работа с SQLite: подключение, миграции, пользователи, кеш PDF, настройки админов."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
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
    # 3: контакты менеджера (Telegram id) — исключаются из рассылок
    """
    CREATE TABLE manager_contacts (
        user_id INTEGER PRIMARY KEY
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
    """Одно соединение с БД на всё время работы бота.

    Транзакция в SQLite принадлежит соединению, а соединение общее для всех задач
    asyncio. Без очереди `commit()` одной задачи записал бы недоделанные изменения
    другой, а чтение увидело бы их до `commit()`. Поэтому каждое обращение к БД
    идёт под замком `_lock`: запись — через `_transaction()`, чтение — через
    `_fetchone()` / `_fetchall()`. Замок не повторно входимый: метод, взявший его,
    не должен вызывать другие публичные методы класса.
    """

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[aiosqlite.Connection]:
        """Транзакция под замком: при выходе — `commit()`, при ошибке — `rollback()`."""
        async with self._lock:
            try:
                yield self._conn
            except BaseException:
                await self._conn.rollback()
                raise
            await self._conn.commit()

    async def _fetchone(self, sql: str, params: Iterable[object] = ()) -> tuple | None:
        async with self._lock, self._conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def _fetchall(self, sql: str, params: Iterable[object] = ()) -> list[tuple]:
        async with self._lock, self._conn.execute(sql, params) as cur:
            return list(await cur.fetchall())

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
        row = await self._fetchone("PRAGMA user_version")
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
            async with self._lock:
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
        async with self._transaction() as conn:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO users (user_id, username, first_seen) VALUES (?, ?, ?)",
                (user_id, username, utc_now_iso(now)),
            )
        return cur.rowcount == 1

    async def all_users(self) -> list[UserRow]:
        """Вся таблица users по порядку первого контакта (для выгрузки /csv)."""
        rows = await self._fetchall(
            "SELECT user_id, username, first_seen, broadcast_sent, broadcast_at, "
            "broadcast_failed_at FROM users ORDER BY first_seen, user_id"
        )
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
        row = await self._fetchone(sql, params)
        return row[0]

    # --- Ежедневный отчёт админам ---

    async def get_daily_stat(self, admin_id: int) -> DailyStatSetting | None:
        row = await self._fetchone(
            "SELECT admin_id, daily_stat_time, daily_stat_last_date "
            "FROM admin_settings WHERE admin_id = ?",
            (admin_id,),
        )
        return DailyStatSetting(*row) if row else None

    async def set_daily_stat(
        self, admin_id: int, time: str | None, sent_date: str | None = None
    ) -> None:
        """Сохраняет время отчёта (None — выключить).

        `sent_date` — считать отчёт за эту дату уже отправленным; None — дату последнего
        отчёта не трогать. Время и дата меняются вместе, одним запросом.
        """
        async with self._transaction() as conn:
            await conn.execute(
                "INSERT INTO admin_settings (admin_id, daily_stat_time, daily_stat_last_date) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT (admin_id) DO UPDATE SET "
                "daily_stat_time = excluded.daily_stat_time, "
                "daily_stat_last_date = "
                "COALESCE(excluded.daily_stat_last_date, daily_stat_last_date)",
                (admin_id, time, sent_date),
            )

    async def daily_stat_subscribers(self) -> list[DailyStatSetting]:
        """Все админы с включённым ежедневным отчётом (в том числе удалённые из ADMIN_IDS)."""
        rows = await self._fetchall(
            "SELECT admin_id, daily_stat_time, daily_stat_last_date FROM admin_settings "
            "WHERE daily_stat_time IS NOT NULL ORDER BY admin_id"
        )
        return [DailyStatSetting(*row) for row in rows]

    async def mark_daily_stat_sent(self, admin_id: int, sent_date: str) -> None:
        async with self._transaction() as conn:
            await conn.execute(
                "UPDATE admin_settings SET daily_stat_last_date = ? WHERE admin_id = ?",
                (sent_date, admin_id),
            )

    # --- Служебные значения «ключ → значение» (используются с этапа 9) ---

    async def get_state(self, key: str) -> str | None:
        row = await self._fetchone("SELECT value FROM state WHERE key = ?", (key,))
        return row[0] if row else None

    async def set_state(self, key: str, value: str | None) -> None:
        async with self._transaction() as conn:
            await conn.execute(
                "INSERT INTO state (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # --- Контакты менеджера (этап 9) ---

    async def replace_manager_contacts(
        self, user_ids: Iterable[int], updated_key: str, updated_at: str
    ) -> None:
        """Заменяет список контактов менеджера целиком и запоминает время обновления.

        Кто пропал из диалогов менеджера, перестаёт исключаться. Удаление, вставка и
        время обновления (`state[updated_key]`) — одна транзакция под замком: при сбое
        остаётся прежний список, а другие задачи не видят таблицу пустой посреди замены.
        """
        async with self._transaction() as conn:
            await conn.execute("DELETE FROM manager_contacts")
            await conn.executemany(
                "INSERT OR IGNORE INTO manager_contacts (user_id) VALUES (?)",
                ((user_id,) for user_id in user_ids),
            )
            await conn.execute(
                "INSERT INTO state (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (updated_key, updated_at),
            )

    async def count_manager_contacts(self) -> int:
        row = await self._fetchone("SELECT COUNT(*) FROM manager_contacts")
        return row[0]

    async def manager_contact_ids(self) -> set[int]:
        rows = await self._fetchall("SELECT user_id FROM manager_contacts")
        return {row[0] for row in rows}

    # --- Кеш PDF (используется с этапа 4) ---

    async def get_pdf(self, file_name: str) -> CachedPdf | None:
        row = await self._fetchone(
            "SELECT file_id, file_size, file_mtime FROM pdf_files WHERE file_name = ?",
            (file_name,),
        )
        return CachedPdf(*row) if row else None

    async def save_pdf(
        self, file_name: str, file_id: str, file_size: int, file_mtime: float
    ) -> None:
        """Сохраняет или обновляет file_id файла вместе с его размером и датой изменения."""
        async with self._transaction() as conn:
            await conn.execute(
                "INSERT INTO pdf_files (file_name, file_id, file_size, file_mtime) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT (file_name) DO UPDATE SET "
                "file_id = excluded.file_id, file_size = excluded.file_size, "
                "file_mtime = excluded.file_mtime",
                (file_name, file_id, file_size, file_mtime),
            )
