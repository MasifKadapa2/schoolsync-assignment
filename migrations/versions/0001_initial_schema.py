"""Initial schema: metadata tables, the ss and clean schemas, and raw_records if missing.

Revision ID: 0001
Revises:
Create Date: 2026-12-15

- Schema `ss` holds our SQL functions (cast functions arrive in 0002).
- Schema `clean` holds the typed tables each build creates at runtime, named from the build's
  UUID (b_<12 hex>_rows / b_<12 hex>_rejected), never from client data.
- `raw_records` belongs to the starter's loader. We create it only if it is missing, with the
  loader's exact DDL, so the service works before `make seed`; downgrade never drops it.
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Copied verbatim from seed/load_seed.py (a test checks they stay identical). A migration is a
# snapshot, so it must not import live code that could change underneath it.
RAW_RECORDS_DDL = """
CREATE TABLE IF NOT EXISTS raw_records (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT        NOT NULL,
    dataset      TEXT        NOT NULL,
    source_file  TEXT        NOT NULL,
    source_row   INTEGER     NOT NULL,
    row_data     JSONB       NOT NULL,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS raw_records_tenant_dataset_idx
    ON raw_records (tenant_id, dataset, source_file, source_row);
"""

UPGRADE = """
CREATE SCHEMA ss;
CREATE SCHEMA clean;

-- One row per (school group, dataset) we have seen. Saving a version locks this row, so two
-- requests for the same dataset take turns. `id` names the dataset's stable view (bonus).
CREATE TABLE datasets (
    id             bigserial   PRIMARY KEY,
    tenant_id      text        NOT NULL,
    dataset        text        NOT NULL,
    active_version integer,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, dataset)
);

-- Every suggestion received, with the design after any approval overrides and its latest result.
CREATE TABLE suggestions (
    id          uuid        PRIMARY KEY,
    tenant_id   text        NOT NULL,
    dataset     text        NOT NULL,
    submitted   jsonb       NOT NULL,
    design      jsonb       NOT NULL,
    decision    text        NOT NULL CHECK (decision IN ('approved', 'needs_review', 'rejected')),
    result      jsonb       NOT NULL,
    version     integer,
    approved_by text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, dataset) REFERENCES datasets (tenant_id, dataset)
);
CREATE INDEX suggestions_tenant_dataset_idx ON suggestions (tenant_id, dataset, created_at);

-- Every value that failed a check (brief rule 1), not only the 10 sample rows in the response.
CREATE TABLE check_failures (
    suggestion_id uuid    NOT NULL REFERENCES suggestions (id) ON DELETE CASCADE,
    check_name    text    NOT NULL,
    column_name   text,
    source_file   text    NOT NULL,
    source_row    integer NOT NULL,
    value         text
);
CREATE INDEX check_failures_suggestion_idx ON check_failures (suggestion_id);

-- Saved versions: numbered 1, 2, 3 per dataset and never changed (brief rule 7).
CREATE TABLE dataset_versions (
    tenant_id     text        NOT NULL,
    dataset       text        NOT NULL,
    version       integer     NOT NULL CHECK (version >= 1),
    columns       jsonb       NOT NULL,
    design_hash   text        NOT NULL,
    change_type   text        NOT NULL CHECK (change_type IN ('first_version', 'column_added',
                      'column_removed', 'column_renamed', 'type_widened', 'other')),
    suggestion_id uuid        NOT NULL REFERENCES suggestions (id),
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset, version),
    FOREIGN KEY (tenant_id, dataset) REFERENCES datasets (tenant_id, dataset)
);

CREATE FUNCTION ss.forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% rows are immutable', TG_TABLE_NAME;
END
$$;
CREATE TRIGGER dataset_versions_immutable
    BEFORE UPDATE OR DELETE ON dataset_versions
    FOR EACH ROW EXECUTE FUNCTION ss.forbid_change();

-- The build queue. Worker threads claim queued rows with FOR UPDATE SKIP LOCKED.
CREATE TABLE build_jobs (
    id            uuid        PRIMARY KEY,
    tenant_id     text        NOT NULL,
    dataset       text        NOT NULL,
    version       integer     NOT NULL,
    status        text        NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    rows_received bigint,
    rows_loaded   bigint,
    rows_rejected bigint,
    error         text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    started_at    timestamptz,
    finished_at   timestamptz,
    heartbeat_at  timestamptz,
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES dataset_versions (tenant_id, dataset, version)
);
CREATE INDEX build_jobs_queued_idx ON build_jobs (created_at) WHERE status = 'queued';

-- The completed build each version serves. Swapping this row is how a rebuild goes live.
CREATE TABLE builds (
    tenant_id      text        NOT NULL,
    dataset        text        NOT NULL,
    version        integer     NOT NULL,
    job_id         uuid        NOT NULL REFERENCES build_jobs (id),
    rows_table     text        NOT NULL CHECK (rows_table ~ '^b_[0-9a-f]{12}_rows$'),
    rejected_table text        NOT NULL CHECK (rejected_table ~ '^b_[0-9a-f]{12}_rejected$'),
    rows_received  bigint      NOT NULL,
    rows_loaded    bigint      NOT NULL,
    rows_rejected  bigint      NOT NULL,
    built_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset, version),
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES dataset_versions (tenant_id, dataset, version),
    CHECK (rows_received = rows_loaded + rows_rejected)
);

-- Old build tables wait here for the janitor, so a reader mid-query can still finish.
CREATE TABLE retired_tables (
    table_name text        PRIMARY KEY CHECK (table_name ~ '^b_[0-9a-f]{12}_(rows|rejected)$'),
    retired_at timestamptz NOT NULL DEFAULT now()
);

-- Every activate and rollback (bonus), so a rollback knows which version was active before.
CREATE TABLE activations (
    id         bigserial   PRIMARY KEY,
    tenant_id  text        NOT NULL,
    dataset    text        NOT NULL,
    version    integer     NOT NULL,
    action     text        NOT NULL CHECK (action IN ('activate', 'rollback')),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, dataset, version) REFERENCES dataset_versions (tenant_id, dataset, version)
);
CREATE INDEX activations_dataset_idx ON activations (tenant_id, dataset, id);
"""

DOWNGRADE = """
DROP TABLE activations;
DROP TABLE retired_tables;
DROP TABLE builds;
DROP TABLE build_jobs;
DROP TABLE dataset_versions;
DROP TABLE check_failures;
DROP TABLE suggestions;
DROP TABLE datasets;
DROP SCHEMA clean CASCADE;
DROP SCHEMA ss CASCADE;
"""


def upgrade() -> None:
    op.execute(RAW_RECORDS_DDL)
    op.execute(UPGRADE)


def downgrade() -> None:
    # raw_records is left alone: it belongs to the loader and holds the schools' data.
    op.execute(DOWNGRADE)
