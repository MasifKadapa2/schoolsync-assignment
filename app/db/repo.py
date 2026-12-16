"""TenantRepo: every metadata query, bound to one school group.

The tenant is fixed when the repository is made (by the request's tenant dependency), and every
query below filters on it. Callers pass names and numbers, never SQL, and every value is a query
parameter.
"""

from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb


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

    def lock_dataset(self, dataset: str) -> None:
        """Create the dataset's row if needed and lock it until the transaction ends.

        Everything that reads the latest version and then saves a new one holds this lock, so two
        requests for the same dataset take turns: the second sees the first's version.
        """
        self.conn.execute(
            "INSERT INTO datasets (tenant_id, dataset) VALUES (%s, %s) ON CONFLICT (tenant_id, dataset) DO NOTHING",
            (self.tenant, dataset),
        )
        self.conn.execute(
            "SELECT 1 FROM datasets WHERE tenant_id = %s AND dataset = %s FOR UPDATE", (self.tenant, dataset)
        )

    def latest_version(self, dataset: str) -> dict[str, Any] | None:
        return self.conn.execute(
            "SELECT version, columns, design_hash FROM dataset_versions"
            " WHERE tenant_id = %s AND dataset = %s ORDER BY version DESC LIMIT 1",
            (self.tenant, dataset),
        ).fetchone()

    def insert_version(
        self, dataset: str, version: int, columns: list[dict], design_hash: str, change_type: str, suggestion_id: UUID
    ) -> None:
        self.conn.execute(
            "INSERT INTO dataset_versions (tenant_id, dataset, version, columns, design_hash, change_type,"
            " suggestion_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (self.tenant, dataset, version, Jsonb(columns), design_hash, change_type, suggestion_id),
        )

    # --- suggestions ------------------------------------------------------------------------

    def insert_suggestion(
        self, suggestion_id: UUID, dataset: str, submitted: dict, design: list[dict], result: dict
    ) -> None:
        self.conn.execute(
            "INSERT INTO suggestions (id, tenant_id, dataset, submitted, design, decision, result, version)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                suggestion_id,
                self.tenant,
                dataset,
                Jsonb(submitted),
                Jsonb(design),
                result["decision"],
                Jsonb(result),
                result["version"],
            ),
        )

    def get_suggestion(self, suggestion_id: UUID, lock: bool = False) -> dict[str, Any] | None:
        query = (
            "SELECT id, dataset, submitted, design, decision, result, version, approved_by FROM suggestions"
            " WHERE id = %s AND tenant_id = %s"
        )
        return self.conn.execute(query + (" FOR UPDATE" if lock else ""), (suggestion_id, self.tenant)).fetchone()

    def approve_suggestion(
        self, suggestion_id: UUID, design: list[dict], result: dict, approved_by: str | None
    ) -> None:
        """Record a person's approval: the design after their changes and the new result."""
        self.conn.execute(
            "UPDATE suggestions SET design = %s, decision = %s, result = %s, version = %s, approved_by = %s,"
            " updated_at = now() WHERE id = %s AND tenant_id = %s",
            (
                Jsonb(design),
                result["decision"],
                Jsonb(result),
                result["version"],
                approved_by,
                suggestion_id,
                self.tenant,
            ),
        )

    def clear_failures(self, suggestion_id: UUID) -> None:
        """Forget a suggestion's failing values before its checks run again (only its own group's)."""
        self.conn.execute(
            "DELETE FROM check_failures f USING suggestions s"
            " WHERE f.suggestion_id = s.id AND s.id = %s AND s.tenant_id = %s",
            (suggestion_id, self.tenant),
        )

    # --- builds -----------------------------------------------------------------------------

    def get_build(self, dataset: str, version: int) -> dict[str, Any] | None:
        """The completed build a version serves, with the version's columns; None if never built."""
        return self.conn.execute(
            "SELECT b.version, b.rows_table, b.rejected_table, v.columns FROM builds b"
            " JOIN dataset_versions v USING (tenant_id, dataset, version)"
            " WHERE b.tenant_id = %s AND b.dataset = %s AND b.version = %s",
            (self.tenant, dataset, version),
        ).fetchone()

    def default_build(self, dataset: str) -> dict[str, Any] | None:
        """The build read when no version is named: the active version's, else the highest built version's."""
        return self.conn.execute(
            "SELECT b.version, b.rows_table, b.rejected_table, v.columns FROM builds b"
            " JOIN dataset_versions v USING (tenant_id, dataset, version)"
            " LEFT JOIN datasets d USING (tenant_id, dataset)"
            " WHERE b.tenant_id = %s AND b.dataset = %s"
            " ORDER BY (b.version = d.active_version) IS TRUE DESC, b.version DESC LIMIT 1",
            (self.tenant, dataset),
        ).fetchone()

    def dataset_known(self, dataset: str) -> bool:
        """The dataset has raw rows or saved versions for this school group."""
        row = self.conn.execute(
            "SELECT EXISTS (SELECT 1 FROM raw_records WHERE tenant_id = %(t)s AND dataset = %(d)s)"
            " OR EXISTS (SELECT 1 FROM dataset_versions WHERE tenant_id = %(t)s AND dataset = %(d)s) AS found",
            {"t": self.tenant, "d": dataset},
        ).fetchone()
        return bool(row["found"])

    # --- activation (bonus) -----------------------------------------------------------------

    def dataset_state(self, dataset: str, lock: bool = False) -> dict[str, Any] | None:
        """The dataset's row (id, active_version). lock=True holds it until the transaction ends."""
        query = "SELECT id, active_version FROM datasets WHERE tenant_id = %s AND dataset = %s"
        return self.conn.execute(query + (" FOR UPDATE" if lock else ""), (self.tenant, dataset)).fetchone()

    def set_active(self, dataset: str, version: int, action: str) -> None:
        self.conn.execute(
            "UPDATE datasets SET active_version = %s WHERE tenant_id = %s AND dataset = %s",
            (version, self.tenant, dataset),
        )
        self.conn.execute(
            "INSERT INTO activations (tenant_id, dataset, version, action) VALUES (%s, %s, %s, %s)",
            (self.tenant, dataset, version, action),
        )

    def activation_log(self, dataset: str) -> list[tuple[int, str]]:
        rows = self.conn.execute(
            "SELECT version, action FROM activations WHERE tenant_id = %s AND dataset = %s ORDER BY id",
            (self.tenant, dataset),
        ).fetchall()
        return [(r["version"], r["action"]) for r in rows]
