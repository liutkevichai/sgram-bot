import logging
from pathlib import Path

import pytest

from bot.services import catalog as catalog_module
from bot.services.catalog import CatalogError, PdfItem, item_key, load_catalog, normalize_file

EXAMPLE = Path(__file__).parent.parent / "catalog.example.toml"


def write_catalog(pdf_dir: Path, content: str, encoding: str = "utf-8") -> None:
    (pdf_dir / "catalog.toml").write_text(content, encoding=encoding)


def make_pdf(pdf_dir: Path, name: str, size: int = 10) -> None:
    path = pdf_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


ENTRY = '[[{section}]]\nbutton = "{button}"\nfile = "{file}"\nmessage = "{message}"\n\n'


def entry(section="guides", button="Гайд 🎁", file="guides/a.pdf", message="<b>Гайд</b>"):
    return ENTRY.format(section=section, button=button, file=file, message=message)


def test_loads_sections_in_order(tmp_path):
    make_pdf(tmp_path, "guides/a.pdf")
    make_pdf(tmp_path, "guides/b.pdf")
    make_pdf(tmp_path, "instr/c.pdf")
    write_catalog(
        tmp_path,
        entry(file="guides/a.pdf", button="A")
        + entry(section="instructions", file="instr/c.pdf", button="C")
        + entry(file="guides/b.pdf", button="B"),
    )
    catalog = load_catalog(tmp_path)
    assert [i.button for i in catalog.guides] == ["A", "B"]
    assert catalog.instructions == (
        PdfItem(item_key("instr/c.pdf"), "C", "instr/c.pdf", "<b>Гайд</b>"),
    )


def test_get_by_key(tmp_path):
    make_pdf(tmp_path, "guides/a.pdf")
    write_catalog(tmp_path, entry())
    catalog = load_catalog(tmp_path)
    assert catalog.get(item_key("guides/a.pdf")).file == "guides/a.pdf"
    assert catalog.get("unknown") is None


def test_missing_catalog_is_fatal(tmp_path):
    with pytest.raises(CatalogError, match="catalog.example.toml"):
        load_catalog(tmp_path)


def test_toml_syntax_error_is_fatal(tmp_path):
    write_catalog(tmp_path, '[[guides]]\nbutton = "без закрывающей кавычки\n')
    with pytest.raises(CatalogError, match="Ошибка в формате"):
        load_catalog(tmp_path)


def test_non_utf8_is_fatal(tmp_path):
    write_catalog(tmp_path, entry(button="Гайд"), encoding="cp1251")
    with pytest.raises(CatalogError, match="UTF-8"):
        load_catalog(tmp_path)


def test_utf8_bom_accepted(tmp_path):
    make_pdf(tmp_path, "guides/a.pdf")
    write_catalog(tmp_path, entry(), encoding="utf-8-sig")
    assert len(load_catalog(tmp_path).guides) == 1


def test_section_not_array_is_fatal(tmp_path):
    write_catalog(tmp_path, '[guides]\nbutton = "A"\n')
    with pytest.raises(CatalogError, match="guides"):
        load_catalog(tmp_path)


def test_empty_catalog(tmp_path):
    write_catalog(tmp_path, "")
    catalog = load_catalog(tmp_path)
    assert catalog.guides == () and catalog.instructions == ()


@pytest.mark.parametrize(
    ("bad_entry", "reason"),
    [
        (entry(file="guides/missing.pdf"), "файл не найден"),
        (entry(button=""), "'button'"),
        ('[[guides]]\nbutton = "A"\nfile = "guides/a.pdf"\n', "'message'"),
        ('[[guides]]\nbutton = "A"\nfile = 5\nmessage = "m"\n', "'file'"),
        (entry(file="../secret.pdf"), "внутри PDF_DIR"),
        (entry(file="guides/empty.pdf"), "пустой"),
        (entry(message="x" * 1025), "длиннее 1024"),
    ],
)
def test_bad_entry_skipped_with_log(tmp_path, caplog, bad_entry, reason):
    make_pdf(tmp_path, "guides/a.pdf")
    make_pdf(tmp_path, "guides/ok.pdf")
    make_pdf(tmp_path, "guides/empty.pdf", size=0)
    write_catalog(tmp_path, bad_entry + entry(file="guides/ok.pdf"))
    with caplog.at_level(logging.ERROR):
        catalog = load_catalog(tmp_path)
    assert [i.file for i in catalog.guides] == ["guides/ok.pdf"]
    assert "запись №1 пропущена" in caplog.text
    assert reason in caplog.text


def test_too_big_file_skipped(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(catalog_module, "MAX_FILE_SIZE", 5)
    make_pdf(tmp_path, "guides/a.pdf", size=6)
    write_catalog(tmp_path, entry())
    assert load_catalog(tmp_path).guides == ()
    assert "больше 50 МБ" in caplog.text


def test_duplicate_file_skipped(tmp_path, caplog):
    make_pdf(tmp_path, "guides/a.pdf")
    write_catalog(tmp_path, entry() + entry(section="instructions"))
    catalog = load_catalog(tmp_path)
    assert len(catalog.guides) == 1
    assert catalog.instructions == ()
    assert "уже есть в каталоге" in caplog.text


def test_unknown_fields_and_sections_warned(tmp_path, caplog):
    make_pdf(tmp_path, "guides/a.pdf")
    write_catalog(tmp_path, entry() + 'extra = 1\n[[videos]]\nbutton = "V"\n')
    catalog = load_catalog(tmp_path)
    assert len(catalog.guides) == 1
    assert "extra" in caplog.text
    assert "videos" in caplog.text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("guides/a.pdf", "guides/a.pdf"),
        ("guides\\a.pdf", "guides/a.pdf"),
        ("  a.pdf ", "a.pdf"),
        ("../a.pdf", None),
        ("/etc/a.pdf", None),
    ],
)
def test_normalize_file(raw, expected):
    assert normalize_file(raw) == expected


def test_key_is_stable_and_short():
    assert item_key("guides/БДСМ гайд.pdf") == item_key("guides/БДСМ гайд.pdf")
    assert item_key("a.pdf") != item_key("b.pdf")
    assert len(item_key("a.pdf")) == 12


def test_example_catalog_is_valid_toml(tmp_path):
    # Образец из репозитория должен читаться, если положить рядом указанные в нём файлы.
    content = EXAMPLE.read_text(encoding="utf-8")
    write_catalog(tmp_path, content)
    make_pdf(tmp_path, "guides/БДСМ гайд.pdf")
    make_pdf(tmp_path, "instr/Инструкция 10.pdf")
    catalog = load_catalog(tmp_path)
    assert len(catalog.guides) == 1 and len(catalog.instructions) == 1
