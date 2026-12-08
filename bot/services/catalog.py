"""Каталог PDF: файл catalog.toml в папке PDF_DIR.

Формат и пример — catalog.example.toml в корне репозитория. Каталог читается один раз
при старте; чтобы применить изменения, бота нужно перезапустить.
"""

import hashlib
import logging
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

logger = logging.getLogger(__name__)

CATALOG_FILE = "catalog.toml"
# Лимит Telegram на файл, отправляемый ботом.
MAX_FILE_SIZE = 50 * 1024 * 1024
# Лимит Telegram на подпись к файлу (сообщение отправляется подписью к PDF).
MAX_CAPTION_LEN = 1024

# Разделы каталога: ключ в TOML -> название для сообщений в логе.
SECTIONS = {"guides": "гайды", "instructions": "инструкции"}
ITEM_FIELDS = ("button", "file", "message")


class CatalogError(Exception):
    """Каталог не найден или не читается целиком."""


@dataclass(frozen=True, slots=True)
class PdfItem:
    key: str  # короткий id для callback_data, вычисляется из пути к файлу
    button: str  # подпись кнопки
    file: str  # путь к PDF относительно PDF_DIR, через "/"
    message: str  # сообщение-подпись к файлу (HTML)


@dataclass(frozen=True, slots=True)
class Catalog:
    guides: tuple[PdfItem, ...] = ()
    instructions: tuple[PdfItem, ...] = ()

    def get(self, key: str) -> PdfItem | None:
        for item in (*self.guides, *self.instructions):
            if item.key == key:
                return item
        return None


def item_key(file: str) -> str:
    """Короткий стабильный id записи: не меняется при перестановке записей в каталоге,
    поэтому кнопки в старых сообщениях продолжают работать."""
    return hashlib.sha1(file.encode("utf-8")).hexdigest()[:12]


def normalize_file(raw: str) -> str | None:
    """Путь относительно PDF_DIR в виде "guides/a.pdf". None — путь ведёт за пределы папки."""
    path = PurePosixPath(raw.strip().replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return None
    return path.as_posix()


def _check_item(raw: object, pdf_dir: Path) -> tuple[PdfItem | None, str | None]:
    """Проверяет одну запись. Возвращает (запись, None) или (None, причина ошибки)."""
    if not isinstance(raw, dict):
        return None, "запись должна быть таблицей [[...]] с полями button, file, message"
    problems = [
        f"поле {name!r} отсутствует или пустое"
        for name in ITEM_FIELDS
        if not isinstance(raw.get(name), str) or not raw[name].strip()
    ]
    if problems:
        return None, "; ".join(problems)
    unknown = set(raw) - set(ITEM_FIELDS)
    if unknown:
        logger.warning(
            "Каталог: неизвестные поля %s у %r — игнорирую", sorted(unknown), raw["file"]
        )

    file = normalize_file(raw["file"])
    if file is None:
        return None, f"путь {raw['file']!r} должен быть внутри PDF_DIR"
    path = pdf_dir / file
    if not path.is_file():
        return None, f"файл не найден: {path}"
    size = path.stat().st_size
    if size == 0:
        return None, f"файл пустой: {path}"
    if size > MAX_FILE_SIZE:
        return None, f"файл больше 50 МБ ({size / 1024 / 1024:.1f} МБ): {path}"
    message = raw["message"].strip()
    if len(message) > MAX_CAPTION_LEN:
        return None, (
            f"сообщение длиннее {MAX_CAPTION_LEN} символов ({len(message)}) — "
            "Telegram не примет такую подпись к файлу"
        )
    return PdfItem(item_key(file), raw["button"].strip(), file, message), None


def load_catalog(pdf_dir: Path) -> Catalog:
    """Читает и проверяет catalog.toml.

    Файла нет или ошибка формата TOML — CatalogError (бот не запускается).
    Ошибка в отдельной записи — запись пропускается, причина пишется в лог.
    """
    path = pdf_dir / CATALOG_FILE
    try:
        # utf-8-sig: Блокнот Windows может сохранить файл с BOM, tomllib его не понимает.
        content = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CatalogError(
            f"Не найден каталог PDF: {path}. Создайте его по образцу catalog.example.toml."
        ) from None
    except UnicodeDecodeError:
        raise CatalogError(f"Каталог {path} должен быть сохранён в кодировке UTF-8.") from None
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as e:
        raise CatalogError(f"Ошибка в формате каталога {path}: {e}") from None

    unknown = set(data) - set(SECTIONS)
    if unknown:
        logger.warning("Каталог: неизвестные разделы %s — игнорирую", sorted(unknown))

    seen: set[str] = set()
    sections: dict[str, tuple[PdfItem, ...]] = {}
    for section, title in SECTIONS.items():
        raw_items = data.get(section, [])
        if not isinstance(raw_items, list):
            raise CatalogError(
                f"Ошибка в каталоге {path}: раздел {section!r} должен состоять из записей "
                f"[[{section}]]"
            )
        items = []
        for number, raw in enumerate(raw_items, start=1):
            item, error = _check_item(raw, pdf_dir)
            if item is not None and item.file in seen:
                item, error = None, f"файл {item.file!r} уже есть в каталоге"
            if item is None:
                logger.error("Каталог: %s, запись №%d пропущена — %s", title, number, error)
                continue
            seen.add(item.file)
            items.append(item)
        sections[section] = tuple(items)
    return Catalog(**sections)
