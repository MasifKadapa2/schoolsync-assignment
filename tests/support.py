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


def load_seed_as(url: str, term: int, prefix: str) -> None:
    """Load a term's seed rows under renamed school groups (green_valley -> <prefix>green_valley).

    Term 2 rows change term 1 numbers, so the tests that need term 2 load term 1 and term 2 under
    their own group names in the same database, and the term 1 tests keep their numbers. The rows
    are the loader's own (read_copy_block); only the first field, the group, is renamed.
    """
    loader = seed_loader()
    folder = loader.HERE if term == 1 else loader.HERE / "term_2"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(loader.DDL)
        for path in sorted(folder.glob("*.sql.gz")):
            lines = [prefix + line for line in loader.read_copy_block(path)]
            keys = sorted({tuple(line.split("\t", 3)[:3]) for line in lines})
            with conn.transaction(), conn.cursor() as cur:
                for tenant, dataset, source_file in keys:
                    cur.execute(
                        "DELETE FROM raw_records WHERE tenant_id = %s AND dataset = %s AND source_file = %s",
                        (tenant, dataset, source_file),
                    )
                with cur.copy(
                    "COPY raw_records (tenant_id, dataset, source_file, source_row, row_data) FROM STDIN"
                ) as copy:
                    for line in lines:
                        copy.write(line + "\n")
        conn.execute("ANALYZE raw_records")


# The approvals a person makes for the term 1 suggestions that need review: the same as
# TERM1_FIXES in tests/public/conftest.py, which our tests do not import (it needs a live server).
TERM1_FIXES = {
    ("green_valley", "students"): [
        {"source_name": "Roll_No", "type": "text"},
        {"source_name": "Section", "part_of_id": True},
    ],
    ("green_valley", "exam_marks"): [
        {"source_name": "Marks", "empty_values": ["AB"]},
        {"source_name": "Subject", "part_of_id": True},
        {"source_name": "Exam", "part_of_id": True},
    ],
    ("sunrise", "classes"): [{"source_name": "Std", "type": "text"}],
    ("sunrise", "exam_marks"): [{"source_name": "Score", "can_be_empty": True}],
}


def seed_suggestion(term: int, tenant: str, dataset: str) -> list[dict]:
    """The columns of a seed suggestion file (suggestions/term_N/<tenant>_<dataset>.json)."""
    import json

    path = ROOT / "suggestions" / f"term_{term}" / f"{tenant}_{dataset}.json"
    return json.loads(path.read_text())["columns"]


def suggest_with(conn, tenant: str, dataset: str, columns: list[dict]) -> dict:
    """POST /suggestions without HTTP: the service, in one transaction on `conn`."""
    from app.api.schemas import SuggestionIn
    from app.db.repo import TenantRepo
    from app.services.suggestions import create_suggestion

    body = SuggestionIn.model_validate({"dataset": dataset, "columns": columns})
    with conn.transaction():
        submitted = body.model_dump(mode="json", exclude_unset=True)
        return create_suggestion(TenantRepo(conn, tenant), submitted, body.to_design())


def approve_with(conn, tenant: str, suggestion_id: str, overrides: list[dict] | None = None) -> dict:
    """POST /suggestions/{id}/approve without HTTP."""
    from app.db.repo import TenantRepo
    from app.services.suggestions import approve_suggestion

    with conn.transaction():
        return approve_suggestion(TenantRepo(conn, tenant), suggestion_id, overrides or [], "tests")


def save_term_1_versions(url: str, prefix: str) -> dict[tuple[str, str], int]:
    """Save every term 1 seed design for the prefixed groups, approving like a person would."""
    from psycopg.rows import dict_row

    saved = {}
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        for tenant in ("green_valley", "sunrise"):
            for path in sorted((ROOT / "suggestions" / "term_1").glob(f"{tenant}_*.json")):
                dataset = path.stem.removeprefix(f"{tenant}_")
                saved[(tenant, dataset)] = _approve_term_1(conn, prefix, tenant, dataset)
    return saved


def _approve_term_1(conn, prefix: str, tenant: str, dataset: str) -> int:
    result = suggest_with(conn, prefix + tenant, dataset, seed_suggestion(1, tenant, dataset))
    if result["decision"] == "needs_review":
        result = approve_with(conn, prefix + tenant, result["suggestion_id"], TERM1_FIXES[(tenant, dataset)])
    if result["decision"] != "approved":
        raise RuntimeError(f"term 1 {tenant}/{dataset} was not approved: {result['decision']}")
    return result["version"]
