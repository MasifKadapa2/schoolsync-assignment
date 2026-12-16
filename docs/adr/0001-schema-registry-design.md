# ADR 0001: How SchoolSync checks, versions and builds tables

**Status:** accepted · **Date:** 2026-12-16

## Context

Many school groups send files whose columns change from term to term. An AI model suggests a typed
design for each file, and it is sometimes wrong. Dashboards need typed tables whose numbers never
change silently. We have one PostgreSQL 16 database and no other services. Builds handle hundreds of
thousands of rows, and column names come from school files, so they are untrusted.

## Decisions

1. **Cast in SQL, once.** Every type and date format is an inlinable `IMMUTABLE` SQL function (migration
   0002) that returns NULL instead of raising. Suggestion checks and builds call the same functions, so
   they cannot disagree. Work is set-based (`INSERT ... SELECT`): 250,000 rows profile in about 1.2 s and
   build in about 1.5 s. A non-inlinable function took 27 s.
2. **One physical table per build, swapped in by pointer.** A build writes `clean.b_<random>_rows` and
   `_rejected`, checks `received = loaded + rejected`, then updates the version's row in `builds`, all
   in one transaction. Readers find tables only through that pointer, so they never see a half-built
   table. Old tables are retired, then dropped by a janitor after 5 minutes. We create these tables at
   run time, not in migrations, because their columns depend on the version. Every fixed table comes
   from a migration.
3. **Names are generated, values are parameters.** Source column names are only ever JSON keys passed
   as bind parameters. Table names come from a random build ID; column names are meanings from a fixed
   list. `app/db/names.py` is the only place identifiers are made, and lint fails on string-built SQL.
4. **Versions are immutable rows** (a trigger forbids updates), identified by a hash of the normalised
   design. Saving one locks the dataset's row, so concurrent identical suggestions make one version.
5. **The queue is a table.** `build_jobs` is claimed with `FOR UPDATE SKIP LOCKED` by worker threads
   inside the service. Heartbeats let a job lost in a crash be requeued (failed after 3 attempts).
6. **Tenant isolation in one dependency** on the tenant router, plus a repository bound to the tenant.
   Another group's data answers 404, the same as data that does not exist.
7. **Synchronous FastAPI, psycopg 3 and raw SQL.** The work is in PostgreSQL, so async gains little,
   and an ORM fits poorly with tables whose columns are decided at run time.
8. **Activation (bonus)** builds and compares first, then switches `active_version` and a stable view
   `clean.ds_<id>_active` in one short transaction (DROP + CREATE, because the column type may change).

## Rejected

- **Casting in Python and loading with COPY**: a second definition of "valid", and slower at scale.
- **One JSONB clean table for all versions**: loses types for dashboards, and versions cannot differ in type.
- **Rebuilding in place** (TRUNCATE and refill): readers would see empty or partial tables.
- **Redis, Celery or another queue**: forbidden here, and unnecessary at this volume.
- **Row-level security alone for isolation**: superuser and owner connections bypass it; it is a second
  layer to add, not the first.

## Production path

Store hashed API keys in a table. Connect as a non-owner role with row-level security as a second layer.
Run build workers as separate processes on the same queue table. Partition `raw_records` by tenant, and
give each tenant its own clean schema, so 50 groups and many versions stay easy to list, grant and drop.
Add metrics for build time and rejection rate. Clean up old versions' builds on a retention policy.
