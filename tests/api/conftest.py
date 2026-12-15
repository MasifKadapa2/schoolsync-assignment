import json
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
KEYS = {tenant: key for key, tenant in json.loads((ROOT / "seed" / "tenants.json").read_text()).items()}
GV, SR = "green_valley", "sunrise"


def headers(tenant: str) -> dict[str, str]:
    return {"X-Api-Key": KEYS[tenant]}


@pytest.fixture
def add_raw_rows(conn):
    """Insert raw rows for a new, uniquely named dataset (like the public kit) and return its name."""
    from psycopg.types.json import Jsonb

    def add(tenant: str, rows: list[dict], name: str | None = None, source_file: str = "test.csv") -> str:
        name = name or f"zz_{uuid.uuid4().hex[:10]}"
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)"
                " VALUES (%s, %s, %s, %s, %s)",
                [(tenant, name, source_file, i, Jsonb(row)) for i, row in enumerate(rows, 1)],
            )
        return name

    return add
