"""Helpers shared by the database tests and their fixtures."""

import importlib.util
from pathlib import Path
from types import ModuleType

import psycopg
from alembic.config import Config
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class DbTestSettings(BaseSettings):
    """Reads TEST_DATABASE_URL the same way the service reads its settings: environment, then .env."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")
    test_database_url: str | None = None


def alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["configure_logger"] = False  # keep pytest's own log capture
    return config


def seed_loader() -> ModuleType:
    """The starter's seed/load_seed.py, imported as a module so tests reuse its own code."""
    spec = importlib.util.spec_from_file_location("load_seed", ROOT / "seed" / "load_seed.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_seed(url: str, term: int) -> None:
    loader = seed_loader()
    folder = loader.HERE if term == 1 else loader.HERE / "term_2"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(loader.DDL)
        for path in sorted(folder.glob("*.sql.gz")):
            loader.load_file(conn, path)
        conn.execute("ANALYZE raw_records")
