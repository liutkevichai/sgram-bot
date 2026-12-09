from pathlib import Path

import pytest

from bot.config import REQUIRED_VARS, ConfigError, load_settings

VALID_ENV = {
    "BOT_TOKEN": "123:abc",
    "MANAGER_URL": "https://t.me/manager",
    "CHANNEL_URL": "https://t.me/channel",
    "PDF_DIR": "files",
    "DB_PATH": "data/bot.db",
}


def test_valid_settings():
    s = load_settings(VALID_ENV)
    assert s.bot_token == "123:abc"
    assert s.manager_url == "https://t.me/manager"
    assert s.pdf_dir == Path("files")
    assert s.db_path == Path("data/bot.db")


def test_values_are_stripped():
    s = load_settings({**VALID_ENV, "BOT_TOKEN": "  123:abc  "})
    assert s.bot_token == "123:abc"


@pytest.mark.parametrize("name", REQUIRED_VARS)
def test_missing_variable(name):
    env = {k: v for k, v in VALID_ENV.items() if k != name}
    with pytest.raises(ConfigError, match=name):
        load_settings(env)


def test_empty_variable_counts_as_missing():
    with pytest.raises(ConfigError, match="BOT_TOKEN"):
        load_settings({**VALID_ENV, "BOT_TOKEN": "   "})


def test_all_missing_listed_at_once():
    with pytest.raises(ConfigError) as exc:
        load_settings({})
    for name in REQUIRED_VARS:
        assert name in str(exc.value)


def test_admin_ids_optional():
    assert load_settings(VALID_ENV).admin_ids == frozenset()
    assert load_settings({**VALID_ENV, "ADMIN_IDS": "  "}).admin_ids == frozenset()


def test_manager_api_optional():
    s = load_settings(VALID_ENV)
    assert (s.manager_api_id, s.manager_api_hash, s.manager_configured) == (None, None, False)


def test_manager_api_loaded():
    s = load_settings({**VALID_ENV, "MANAGER_API_ID": " 12345 ", "MANAGER_API_HASH": "abc"})
    assert (s.manager_api_id, s.manager_api_hash, s.manager_configured) == (12345, "abc", True)
    assert s.manager_session_path == Path("data/manager.session")


def test_manager_api_only_one_given():
    with pytest.raises(ConfigError, match="MANAGER_API_HASH"):
        load_settings({**VALID_ENV, "MANAGER_API_ID": "12345"})


def test_admin_ids_parsed_with_spaces():
    s = load_settings({**VALID_ENV, "ADMIN_IDS": "123456789 , 987654321,"})
    assert s.admin_ids == {123456789, 987654321}


@pytest.mark.parametrize("raw", ["123,abc", "-5", "12.3", "@admin"])
def test_admin_ids_invalid(raw):
    with pytest.raises(ConfigError, match="ADMIN_IDS"):
        load_settings({**VALID_ENV, "ADMIN_IDS": raw})


def test_env_example_lists_all_variables():
    # .env.example — образец для сервера: в нём должны быть все переменные, которые читает бот.
    example = Path(__file__).parent.parent / ".env.example"
    keys = {
        line.split("=", 1)[0].strip()
        for line in example.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    assert keys == {*REQUIRED_VARS, "ADMIN_IDS", "MANAGER_API_ID", "MANAGER_API_HASH"}


@pytest.mark.parametrize("name", ["MANAGER_URL", "CHANNEL_URL"])
def test_url_must_be_link(name):
    with pytest.raises(ConfigError, match=name):
        load_settings({**VALID_ENV, name: "t.me/something"})
