"""The first migration copies the loader's raw_records DDL; they must never drift apart."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normalised(sql: str) -> str:
    return " ".join(sql.split())


def test_migration_creates_raw_records_exactly_as_the_loader_does():
    loader = load(ROOT / "seed" / "load_seed.py", "load_seed")
    migration = load(ROOT / "migrations" / "versions" / "0001_initial_schema.py", "migration_0001")

    assert normalised(migration.RAW_RECORDS_DDL) == normalised(loader.DDL)
