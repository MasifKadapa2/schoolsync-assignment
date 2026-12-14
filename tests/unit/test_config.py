from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

OUR_VARIABLES = ("DATABASE_URL", "TENANTS_FILE", "LOG_LEVEL", "BUILD_WORKERS")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """Tests must not depend on whatever the developer's shell has exported."""
    for name in OUR_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def test_environment_variable_beats_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL=postgresql://from-file/db\nLOG_LEVEL=DEBUG\n")
    monkeypatch.setenv("DATABASE_URL", "postgresql://from-env/db")

    settings = Settings(_env_file=env_file)

    assert settings.database_url == "postgresql://from-env/db"  # the environment wins
    assert settings.log_level == "DEBUG"  # only in the file, so the file's value is used


def test_defaults():
    settings = Settings(_env_file=None, database_url="postgresql://localhost/db")

    assert settings.tenants_file == Path("seed/tenants.json")
    assert settings.log_level == "INFO"
    assert settings.build_workers == 2


def test_database_url_is_required():
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None)


@pytest.mark.parametrize("name, value", [("LOG_LEVEL", "LOUD"), ("BUILD_WORKERS", "0")])
def test_invalid_values_are_refused(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://localhost/db")
