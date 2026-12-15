"""TenantRepo: every metadata query, bound to one school group.

The tenant is fixed when the repository is made (by the request's tenant dependency), and every
query below filters on it. Callers pass names and numbers, never SQL, and every value is a query
parameter.
"""

from typing import Any

from psycopg import Connection


class TenantRepo:
    def __init__(self, conn: Connection, tenant: str) -> None:
        self.conn, self.tenant = conn, tenant

    # --- datasets ---------------------------------------------------------------------------

    def dataset_has_rows(self, dataset: str) -> bool:
        """A dataset exists for a tenant when it has at least one raw row (contract)."""
        row = self.conn.execute(
            "SELECT EXISTS (SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s) AS found",
            (self.tenant, dataset),
        ).fetchone()
        return bool(row["found"])

    # --- versions ---------------------------------------------------------------------------

    def list_versions(self, dataset: str) -> list[dict[str, Any]]:
        return self.conn.execute(
            "SELECT version, change_type, created_at FROM dataset_versions"
            " WHERE tenant_id = %s AND dataset = %s ORDER BY version",
            (self.tenant, dataset),
        ).fetchall()

    def get_version(self, dataset: str, version: int) -> dict[str, Any] | None:
        return self.conn.execute(
            "SELECT version, change_type, columns, design_hash, created_at FROM dataset_versions"
            " WHERE tenant_id = %s AND dataset = %s AND version = %s",
            (self.tenant, dataset, version),
        ).fetchone()
