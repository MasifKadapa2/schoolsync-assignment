# SchoolSync. On a machine with only Python 3.11+ and PostgreSQL 16:
#   make setup migrate seed run   starts the service, and   make test   runs all the tests.
# Settings come from environment variables, or a .env file for local work (see .env.example).
# Every recipe calls the virtual environment's programs directly, so nothing needs activating.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin
HOST   ?= 127.0.0.1
PORT   ?= 8000

.PHONY: setup migrate seed seed-term2 reset-db run test test-fast test-public lint format

setup:    ## create the virtual environment and install the service with its dev tools
	@$(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
		|| { echo "Python 3.11 or later is required (found: $$($(PYTHON) --version))."; exit 1; }
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --quiet --upgrade pip
	$(BIN)/python -m pip install --quiet -e ".[dev]"

migrate:  ## create every table the service needs, on an empty database
	$(BIN)/alembic upgrade head

seed:     ## load the term 1 raw rows with the unchanged seed/load_seed.py
	$(BIN)/python -m app.tools.seed --term 1

seed-term2: ## load the rows that arrive in term 2
	$(BIN)/python -m app.tools.seed --term 2

reset-db: ## local only: drop our tables and raw_records (asks first), then migrate again
	$(BIN)/python -m app.tools.reset_db
	$(BIN)/alembic upgrade head

run:      ## start the API on http://localhost:8000
	$(BIN)/uvicorn app.main:create_app --factory --host $(HOST) --port $(PORT) --no-access-log

test: test-fast test-public  ## every test: ours, then the public tests against a running service

test-fast: ## unit, database (TEST_DATABASE_URL) and API tests, in process
	$(BIN)/pytest

test-public: ## the given public tests, against a service using DATABASE_URL (see the script)
	$(BIN)/python scripts/run_public_tests.py

lint:     ## check style, import order and security rules
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:   ## fix formatting and import order
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .
