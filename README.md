# SchoolSync

SchoolSync turns the files schools send (attendance, marks, student lists) into typed, clean tables
that dashboards can trust. An AI model suggests a table design for each file; this service checks
the suggestion against every raw row, saves approved designs as numbered versions, and builds a
clean table for a version in the background, recording every value it could not load.

Each school group (tenant) sees only its own data. The API is fixed by [`openapi.yaml`](openapi.yaml).
Design choices and what was decided against are in the [ADR](docs/adr/0001-schema-registry-design.md);
what we would change in the API is in [docs/openapi-notes.md](docs/openapi-notes.md).

## Quick start

You need **Python 3.11+** and **PostgreSQL 16**. Nothing else: no Docker, no queue, no cache.

**1. Create two databases** (once). The service's role must own them, because migrations create
schemas. The tests wipe the test database, so it must be a separate one.

```bash
psql -U postgres -c "CREATE ROLE schoolsync LOGIN PASSWORD 'schoolsync'"
psql -U postgres -c "CREATE DATABASE schoolsync OWNER schoolsync"
psql -U postgres -c "CREATE DATABASE schoolsync_test OWNER schoolsync"
```

**2. Settings.** Copy the example. Real environment variables always win over `.env`.

```bash
cp .env.example .env          # then edit DATABASE_URL and TEST_DATABASE_URL if yours differ
```

**3. Install, create the tables, load the data, start the service:**

```bash
make setup migrate seed run   # the API is now on http://localhost:8000
```

**4. Run every test** (in another terminal):

```bash
make test
```

| Target | What it does |
| --- | --- |
| `make setup` | Creates `.venv` and installs the service with its dev tools (checks for Python 3.11+) |
| `make migrate` | Creates every table, schema and SQL function (Alembic), on an empty database |
| `make seed` | Loads the term 1 raw rows with the unchanged `seed/load_seed.py` |
| `make seed-term2` | Loads the rows that arrive in term 2 |
| `make run` | Starts the API on `http://localhost:8000` (`HOST=` and `PORT=` to change) |
| `make test` | `test-fast`, then `test-public` |
| `make test-fast` | Our unit, database and API tests (about 35 s), against `TEST_DATABASE_URL` |
| `make test-public` | The given public tests, against a service it starts on `DATABASE_URL` |
| `make reset-db` | Local only: drops our tables and `raw_records` (asks first), then migrates again |
| `make lint` / `make format` | ruff: style, imports and security rules (including string-built SQL) |

## A walk-through with curl

Every request needs the school group's key in `X-Api-Key` (keys are in `seed/tenants.json`).

```bash
API=http://localhost:8000/v1/tenants/green_valley
KEY=gv_live_7f3a9c51e2
```

**Check a suggestion.** Every check runs over every raw row, inside PostgreSQL.

```bash
curl -s -X POST $API/suggestions -H "X-Api-Key: $KEY" -H 'Content-Type: application/json' \
     -d @suggestions/term_1/green_valley_exam_marks.json
```

The answer is `needs_review`: `type_cast` on Marks fails (160 of 20,000 values are `AB`), and
`id_unique` fails (Roll_No alone repeats). Each check names its column and up to 10 sample rows,
and every failing value is stored.

**Approve it with fixes.** Changes are merged by `source_name`; data checks must then pass.

```bash
curl -s -X POST $API/suggestions/<suggestion_id>/approve -H "X-Api-Key: $KEY" \
     -H 'Content-Type: application/json' -d '{"approved_by": "priya", "columns": [
       {"source_name": "Marks",   "empty_values": ["AB"]},
       {"source_name": "Subject", "part_of_id": true},
       {"source_name": "Exam",    "part_of_id": true}]}'
# {"decision": "approved", "version": 1, ...}
```

Sending only the Marks fix answers `409 checks_failed`, with the new result, and saves nothing.

**Build the clean table** (returns 202 at once), then follow the job:

```bash
curl -s -X POST $API/datasets/exam_marks/builds -H "X-Api-Key: $KEY" \
     -H 'Content-Type: application/json' -d '{"version": 1}'
# {"job_id": "a0b696d4-..."}
curl -s $API/jobs/<job_id> -H "X-Api-Key: $KEY"
# {"status": "succeeded", "rows_received": 20000, "rows_loaded": 20000, "rows_rejected": 0, ...}
```

**Read rows and rejected values**, page by page (pass `next_cursor` back as `cursor`):

```bash
curl -s "$API/datasets/exam_marks/rows?version=1&limit=2" -H "X-Api-Key: $KEY"
# {"rows": [{"source_file": "gv_marks_term1.xlsx", "source_row": 1, "student_id": "000001",
#            "subject": "English", "exam": "Unit Test 1", "marks": 23, "max_marks": 50}, ...],
#  "next_cursor": "eyJ2IjoxLCJzIjoyfQ"}
curl -s "$API/datasets/exam_marks/rejected?version=1" -H "X-Api-Key: $KEY"
```

**Check a join before a dashboard uses it** (after building `students` the same way):

```bash
curl -s -X POST $API/joins/check -H "X-Api-Key: $KEY" -H 'Content-Type: application/json' \
     -d '{"left": {"dataset": "exam_marks", "column": "student_id"},
          "right": {"dataset": "students", "column": "student_id"}}'
# {"kind": "many_to_many", "double_counts": true, "decision": "unsafe", ...}   (000417 is in two sections)
```

**Make a version the one dashboards read** (bonus), and go back:

```bash
curl -s -X POST $API/datasets/exam_marks/versions/1/activate -H "X-Api-Key: $KEY"
curl -s -X POST $API/datasets/exam_marks/versions/2/rollback -H "X-Api-Key: $KEY"
```

Errors are `application/problem+json`, with a `request_id` that is also in the logs:

```json
{"type": "https://schoolsync.dev/problems/unauthorized", "title": "Missing or unknown API key",
 "status": 401, "detail": "Send your school group's API key in the X-Api-Key header.",
 "request_id": "0650844d2b544431887b5d3e3ae9c5d5"}
```

## Term 2

Term 2 rows add to term 1. Load them, then send the term 2 suggestions:

```bash
make seed-term2
curl -s -X POST $API/suggestions -H "X-Api-Key: $KEY" -H 'Content-Type: application/json' \
     -d @suggestions/term_2/green_valley_exam_marks.json      # approved: type_widened (Marks -> decimal)
```

The public tests marked `term1` skip once term 2 is loaded. To run the whole cycle again:
`make reset-db seed`.

## Tests

| Layer | Where | Needs |
| --- | --- | --- |
| Unit: every rule, passing and failing cases | `tests/unit` | nothing |
| Database: casting, profiling, the builder, the queue, term 2 | `tests/db` | `TEST_DATABASE_URL` |
| API: every route in process, isolation, hostile names, the bonus | `tests/api` | `TEST_DATABASE_URL` |
| Public: the given 22 tests over HTTP | `tests/public` | a service on `DATABASE_URL` |

```bash
.venv/bin/pytest tests/unit              # seconds, no database
.venv/bin/pytest -m "not slow"           # skip the three 250,000-row tests
.venv/bin/pytest -k hostile -v           # one topic
.venv/bin/python scripts/run_public_tests.py -k join     # public tests, by name
BASE_URL=http://localhost:8000 .venv/bin/python scripts/run_public_tests.py   # against your own server
```

The database tests wipe `TEST_DATABASE_URL` at the start of each run and load the seed into it.
Term 2 tests load term 1 and term 2 under their own group names (`t2_green_valley`), so both
terms are tested in one run without changing term 1 numbers.

## How it works

```
POST /suggestions ─► profile every raw row in one SQL pass ─► rules decide ─► save a version (one transaction)
POST /builds ──────► job queue (a table) ─► worker thread builds new tables to the side ─► pointer swap
GET  /rows ────────► builds pointer ─► that build's table, one snapshot per page
```

| Layer | Folder | Holds |
| --- | --- | --- |
| API | `app/api` | Routes, request and response models, the tenant check (`deps.py`) |
| Services | `app/services` | One function per use case, in one transaction |
| Rules | `app/rules` | Plain functions with no database: checks, decisions, change types, joins, cursors |
| Database | `app/db` | SQL: profiling, the builder, the queue, reads; `names.py` is the only place SQL names are made |
| Workers | `app/worker.py` | Build threads and housekeeping (heartbeats, requeues, dropping old tables) |
| Migrations | `migrations/versions` | Every table, schema and cast function |

Things worth knowing before you change code:

- **Casting is defined once**, as SQL functions in migration `0002`. Checks and builds both call
  them, so a check that counts 125 bad dates and a build that rejects 125 rows cannot disagree.
- **No client string becomes SQL.** Values are bind parameters. Table names are generated
  (`clean.b_<12 hex>_rows`), and column names are meanings from a fixed list. All go through
  `app/db/names.py`, and ruff's S608 rule fails the lint on string-built SQL.
- **Tenants are kept apart in one place**: `current_tenant` in `app/api/deps.py` guards every tenant
  route, and `TenantRepo` adds the tenant to every query.
- **Logs** are JSON lines on stdout, each with `request_id` and `tenant` (`LOG_LEVEL` sets the level).

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | (required) | The service's database |
| `TEST_DATABASE_URL` | (for tests) | A separate, disposable database: the tests wipe it |
| `TENANTS_FILE` | `seed/tenants.json` | JSON object mapping API keys to school groups |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `BUILD_WORKERS` | `2` | Build threads (1 to 16) |
| `STATEMENT_TIMEOUT_SECONDS` | `30` | Longest single SQL statement for an API request |
| `BUILD_STATEMENT_TIMEOUT_SECONDS` | `600` | The same, for a build |
| `RETIRED_TABLE_GRACE_SECONDS` | `300` | How long a replaced build stays readable before it is dropped |
| `STALE_JOB_SECONDS` | `120` | A running job silent this long has lost its worker and is requeued |
| `DB_POOL_SIZE`, `MAX_BODY_BYTES`, `JOB_POLL_SECONDS`, `HOUSEKEEPING_SECONDS` | see `app/config.py` | Tuning |

## Troubleshooting

- **`make migrate` fails with "permission denied for database"**: the role in `DATABASE_URL` must be
  able to create schemas; make it the database's owner (step 1).
- **`psql` or the server is the wrong version**: `psql --version` and `SELECT version();` should both say 16.
  On macOS, an old Homebrew `psql` can come first on `PATH`.
- **"Refusing to wipe the service's database"**: `TEST_DATABASE_URL` points at the same database as
  `DATABASE_URL`; give the tests a separate one.
- **Port 8000 is in use**: `make run PORT=8001`. The public test runner picks its own port (8765,
  or `PUBLIC_TESTS_PORT`).
- **Term 1 public tests are skipped**: term 2 is loaded; `make reset-db seed` goes back to term 1.
