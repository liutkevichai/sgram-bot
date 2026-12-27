"""Работа с SQLite: подключение, миграции, пользователи, кеш PDF, настройки админов,
регулярная и разовая рассылки."""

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
    # 2: настройки админов (ежедневный отчёт)
    """
    CREATE TABLE admin_settings (
        admin_id             INTEGER PRIMARY KEY,
        daily_stat_time      TEXT NULL,
        daily_stat_last_date TEXT NULL
    );
    """,
    # 3: время первого «Продолжить» в разделе «подарок за отзыв» (рассылки могут пропускать)
    """
    ALTER TABLE users ADD COLUMN review_gift_at TEXT NULL;
    """,
    # 4: настройки регулярной рассылки — одна строка (id = 1)
    """
    CREATE TABLE broadcast_settings (
        id                  INTEGER PRIMARY KEY CHECK (id = 1),
        enabled             INTEGER NOT NULL DEFAULT 0,
        send_time           TEXT NOT NULL,
        days                INTEGER NOT NULL,
        exclude_review_gift INTEGER NOT NULL,
        text_html           TEXT NOT NULL DEFAULT '',
        media_type          TEXT NULL,
        media_file_id       TEXT NULL,
        updated_at          TEXT NOT NULL,
        updated_by          INTEGER NOT NULL,
        last_run_date       TEXT NULL
    );
    """,
    # 5: запланированная разовая рассылка — одна строка (id = 1), удаляется после отправки.
    # progress_user_id: NULL — ещё не начата; иначе — id последнего обработанного пользователя.
    """
    CREATE TABLE scheduled_broadcast (
        id                  INTEGER PRIMARY KEY CHECK (id = 1),
        send_at             TEXT NOT NULL,
        exclude_review_gift INTEGER NOT NULL,
        text_html           TEXT NOT NULL DEFAULT '',
        media_type          TEXT NULL,
        media_file_id       TEXT NULL,
        created_at          TEXT NOT NULL,
        created_by          INTEGER NOT NULL,
        progress_user_id    INTEGER NULL,
        delivered           INTEGER NOT NULL DEFAULT 0,
        failed              INTEGER NOT NULL DEFAULT 0,
        excluded            INTEGER NOT NULL DEFAULT 0,
        skipped_blocked     INTEGER NOT NULL DEFAULT 0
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
    review_gift_at: str | None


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
class BroadcastSettings:
    """Настройки регулярной рассылки (строка таблицы broadcast_settings).

    `send_time` — `ЧЧ:ММ` по Москве; `media_type` — None (только текст), `photo` или
    `document`; `last_run_date` — московская дата последнего запуска (`2026-12-08`).
    """

    enabled: bool
    send_time: str
    days: int
    exclude_review_gift: bool
    text_html: str
    media_type: str | None
    media_file_id: str | None
    updated_at: str
    updated_by: int
    last_run_date: str | None


@dataclass(frozen=True, slots=True)
class OnceCounts:
    """Итоги разовой рассылки (копятся в БД по ходу отправки)."""

    delivered: int = 0
    failed: int = 0  # не дошло: заблокировал бота сейчас или ошибка отправки
    excluded: int = 0  # есть отметка review_gift_at (при включённом исключении)
    skipped_blocked: int = 0  # заблокировал бота раньше — не отправлялось


@dataclass(frozen=True, slots=True)
class ScheduledBroadcast:
    """Запланированная разовая рассылка (строка таблицы scheduled_broadcast).

    `send_at`, `created_at` — UTC, ISO 8601; `progress_user_id` — None, пока не начата,
    иначе id последнего обработанного пользователя (0 — начата, никого ещё не обработала).
    """

    send_at: str
    exclude_review_gift: bool
    text_html: str
    media_type: str | None
    media_file_id: str | None
    created_at: str
    created_by: int
    progress_user_id: int | None
    counts: OnceCounts

    @property
    def started(self) -> bool:
        return self.progress_user_id is not None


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
            "broadcast_failed_at, review_gift_at FROM users ORDER BY first_seen, user_id"
        ) as cur:
            rows = await cur.fetchall()
        return [UserRow(*row) for row in rows]

    async def mark_review_gift(self, user_id: int, now: datetime | None = None) -> bool:
        """Запоминает первое нажатие «Продолжить» в разделе «подарок за отзыв».

        Повторные нажатия время не меняют. Возвращает True, если отметка поставлена сейчас.
        """
        cur = await self._conn.execute(
            "UPDATE users SET review_gift_at = ? WHERE user_id = ? AND review_gift_at IS NULL",
            (utc_now_iso(now), user_id),
        )
        await self._conn.commit()
        return cur.rowcount == 1

    async def clear_broadcast_failed(self, user_id: int) -> bool:
        """Снимает отметку «рассылка не дошла» — пользователь снова пишет боту.

        Возвращает True, если отметка была.
        """
        cur = await self._conn.execute(
            "UPDATE users SET broadcast_failed_at = NULL "
            "WHERE user_id = ? AND broadcast_failed_at IS NOT NULL",
            (user_id,),
        )
        await self._conn.commit()
        return cur.rowcount == 1

    # --- Рассылки: получатели и отметки ---

    async def regular_recipients(
        self, first_seen_before: datetime, exclude_review_gift: bool, after_id: int, limit: int
    ) -> list[int]:
        """Получатели регулярной рассылки с `user_id > after_id`, по возрастанию id.

        Регулярную рассылку ещё не получали, не заблокировали бота, впервые пришли раньше
        `first_seen_before`; при `exclude_review_gift` — нет отметки `review_gift_at`.
        Читается порциями, поэтому условия проверяются почти в момент отправки.
        """
        sql = (
            "SELECT user_id FROM users WHERE broadcast_sent = 0 "
            "AND broadcast_failed_at IS NULL AND first_seen < ? AND user_id > ?"
        )
        if exclude_review_gift:
            sql += " AND review_gift_at IS NULL"
        sql += " ORDER BY user_id LIMIT ?"
        async with self._conn.execute(
            sql, (utc_now_iso(first_seen_before), after_id, limit)
        ) as cur:
            rows = await cur.fetchall()
        return [row[0] for row in rows]

    async def count_regular_recipients(
        self, first_seen_before: datetime, exclude_review_gift: bool
    ) -> int:
        """Сколько пользователей сейчас подходит под регулярную рассылку."""
        sql = (
            "SELECT COUNT(*) FROM users WHERE broadcast_sent = 0 "
            "AND broadcast_failed_at IS NULL AND first_seen < ?"
        )
        if exclude_review_gift:
            sql += " AND review_gift_at IS NULL"
        async with self._conn.execute(sql, (utc_now_iso(first_seen_before),)) as cur:
            row = await cur.fetchone()
        return row[0]

    async def mark_broadcast_delivered(self, user_id: int, now: datetime | None = None) -> None:
        """Регулярная рассылка доставлена: больше этому пользователю не отправляется."""
        await self._conn.execute(
            "UPDATE users SET broadcast_sent = 1, broadcast_at = ? WHERE user_id = ?",
            (utc_now_iso(now), user_id),
        )
        await self._conn.commit()

    async def mark_broadcast_failed(self, user_id: int, now: datetime | None = None) -> None:
        """Рассылка не дошла (бот заблокирован): рассылки этому пользователю не отправляются."""
        await self._conn.execute(
            "UPDATE users SET broadcast_failed_at = ? WHERE user_id = ?",
            (utc_now_iso(now), user_id),
        )
        await self._conn.commit()

    # --- Настройки регулярной рассылки ---

    async def get_broadcast(self) -> BroadcastSettings | None:
        """Настройки регулярной рассылки; None — ещё не настраивалась."""
        async with self._conn.execute(
            "SELECT enabled, send_time, days, exclude_review_gift, text_html, media_type, "
            "media_file_id, updated_at, updated_by, last_run_date "
            "FROM broadcast_settings WHERE id = 1"
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        enabled, send_time, days, exclude, *rest = row
        return BroadcastSettings(bool(enabled), send_time, days, bool(exclude), *rest)

    async def save_broadcast(
        self,
        *,
        send_time: str,
        days: int,
        exclude_review_gift: bool,
        text_html: str,
        media_type: str | None,
        media_file_id: str | None,
        updated_by: int,
        run_date: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Сохраняет настройки и включает рассылку.

        `run_date` — считать рассылку за эту дату уже выполненной; None — дату последнего
        запуска не трогать.
        """
        await self._conn.execute(
            "INSERT INTO broadcast_settings (id, enabled, send_time, days, exclude_review_gift, "
            "text_html, media_type, media_file_id, updated_at, updated_by, last_run_date) "
            "VALUES (1, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET enabled = 1, "
            "send_time = excluded.send_time, days = excluded.days, "
            "exclude_review_gift = excluded.exclude_review_gift, "
            "text_html = excluded.text_html, media_type = excluded.media_type, "
            "media_file_id = excluded.media_file_id, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by, "
            "last_run_date = COALESCE(excluded.last_run_date, last_run_date)",
            (
                send_time,
                days,
                int(exclude_review_gift),
                text_html,
                media_type,
                media_file_id,
                utc_now_iso(now),
                updated_by,
                run_date,
            ),
        )
        await self._conn.commit()

    async def set_broadcast_enabled(self, enabled: bool, run_date: str | None = None) -> bool:
        """Включает или выключает рассылку; `run_date` — как в `save_broadcast`.

        Возвращает False, если рассылка ещё не настраивалась.
        """
        cur = await self._conn.execute(
            "UPDATE broadcast_settings SET enabled = ?, "
            "last_run_date = COALESCE(?, last_run_date) WHERE id = 1",
            (int(enabled), run_date),
        )
        await self._conn.commit()
        return cur.rowcount == 1

    async def mark_broadcast_run(self, run_date: str) -> None:
        """Запоминает московскую дату последнего запуска регулярной рассылки."""
        await self._conn.execute(
            "UPDATE broadcast_settings SET last_run_date = ? WHERE id = 1", (run_date,)
        )
        await self._conn.commit()

    # --- Разовая рассылка ---
    # Строка «начата» (progress_user_id IS NOT NULL) не заменяется и не удаляется командами
    # админа: проверка и изменение — в одном запросе, без гонки с планировщиком.

    async def get_once(self) -> ScheduledBroadcast | None:
        """Запланированная (или идущая) разовая рассылка; None — нет."""
        async with self._conn.execute(
            "SELECT send_at, exclude_review_gift, text_html, media_type, media_file_id, "
            "created_at, created_by, progress_user_id, delivered, failed, excluded, "
            "skipped_blocked FROM scheduled_broadcast WHERE id = 1"
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        send_at, exclude, *rest = row[:8]
        return ScheduledBroadcast(send_at, bool(exclude), *rest, counts=OnceCounts(*row[8:]))

    async def save_once(
        self,
        *,
        send_at: datetime,
        exclude_review_gift: bool,
        text_html: str,
        media_type: str | None,
        media_file_id: str | None,
        created_by: int,
        now: datetime | None = None,
    ) -> bool:
        """Сохраняет разовую рассылку, заменяя ещё не начатую.

        Возвращает False, если сейчас идёт разовая рассылка (её заменить нельзя).
        """
        cur = await self._conn.execute(
            "INSERT INTO scheduled_broadcast (id, send_at, exclude_review_gift, text_html, "
            "media_type, media_file_id, created_at, created_by) "
            "VALUES (1, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET send_at = excluded.send_at, "
            "exclude_review_gift = excluded.exclude_review_gift, "
            "text_html = excluded.text_html, media_type = excluded.media_type, "
            "media_file_id = excluded.media_file_id, created_at = excluded.created_at, "
            "created_by = excluded.created_by "
            "WHERE scheduled_broadcast.progress_user_id IS NULL",
            (
                utc_now_iso(send_at),
                int(exclude_review_gift),
                text_html,
                media_type,
                media_file_id,
                utc_now_iso(now),
                created_by,
            ),
        )
        await self._conn.commit()
        return cur.rowcount == 1

    async def cancel_once(self) -> bool:
        """Отменяет ещё не начатую разовую рассылку. False — нечего отменять или уже идёт."""
        cur = await self._conn.execute(
            "DELETE FROM scheduled_broadcast WHERE id = 1 AND progress_user_id IS NULL"
        )
        await self._conn.commit()
        return cur.rowcount == 1

    async def start_once(self, now: datetime) -> bool:
        """Отмечает разовую рассылку начатой, если её время наступило.

        Уже начатая (перезапуск посреди отправки) остаётся с прежним прогрессом.
        False — рассылки нет (отменили) или её время ещё не пришло (заменили).
        """
        cur = await self._conn.execute(
            "UPDATE scheduled_broadcast SET progress_user_id = COALESCE(progress_user_id, 0) "
            "WHERE id = 1 AND send_at <= ?",
            (utc_now_iso(now),),
        )
        await self._conn.commit()
        return cur.rowcount == 1

    async def save_once_progress(self, user_id: int, counts: OnceCounts) -> None:
        """Запоминает, до какого пользователя дошла разовая рассылка, и итоги на сейчас."""
        await self._conn.execute(
            "UPDATE scheduled_broadcast SET progress_user_id = ?, delivered = ?, failed = ?, "
            "excluded = ?, skipped_blocked = ? WHERE id = 1",
            (user_id, counts.delivered, counts.failed, counts.excluded, counts.skipped_blocked),
        )
        await self._conn.commit()

    async def finish_once(self) -> None:
        """Разовая рассылка закончена (или остановлена): строка удаляется."""
        await self._conn.execute("DELETE FROM scheduled_broadcast WHERE id = 1")
        await self._conn.commit()

    async def once_candidates(self, after_id: int, limit: int) -> list[tuple[int, bool, bool]]:
        """Все пользователи с `user_id > after_id` по возрастанию id, порцией до `limit`.

        Для каждого: (user_id, заблокировал ли бота, есть ли отметка review_gift_at) —
        кому отправлять, решает рассылка, она же считает исключённых.
        """
        async with self._conn.execute(
            "SELECT user_id, broadcast_failed_at IS NOT NULL, review_gift_at IS NOT NULL "
            "FROM users WHERE user_id > ? ORDER BY user_id LIMIT ?",
            (after_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [(user_id, bool(blocked), bool(gift)) for user_id, blocked, gift in rows]

    async def count_once_recipients(self, exclude_review_gift: bool) -> int:
        """Сколько пользователей сейчас получили бы разовую рассылку."""
        sql = "SELECT COUNT(*) FROM users WHERE broadcast_failed_at IS NULL"
        if exclude_review_gift:
            sql += " AND review_gift_at IS NULL"
        async with self._conn.execute(sql) as cur:
            row = await cur.fetchone()
        return row[0]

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
