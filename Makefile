# SchoolSync. On a machine with only Python 3.11+ and PostgreSQL 16:
#   make setup migrate seed run   starts the service, and   make test   runs all the tests.
# Settings come from environment variables, or a .env file for local work (see .env.example).
# Every recipe calls the virtual environment's programs directly, so nothing needs activating.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin
HOST   ?= 127.0.0.1
PORT   ?= 8000

.PHONY: setup migrate seed run test lint format

setup:    ## create the virtual environment and install the service with its dev tools
	@$(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
		|| { echo "Python 3.11 or later is required (found: $$($(PYTHON) --version))."; exit 1; }
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --quiet --upgrade pip
	$(BIN)/python -m pip install --quiet -e ".[dev]"

migrate:  ## create every table the service needs, on an empty database
	@echo "TODO: make migrate (commit 2)" && exit 1

seed:     ## load the raw rows with the unchanged seed/load_seed.py
	@echo "TODO: make seed (commit 2)" && exit 1

run:      ## start the API on http://localhost:8000
	$(BIN)/uvicorn app.main:create_app --factory --host $(HOST) --port $(PORT)

test:     ## unit and API tests (database and public tests join in later commits)
	$(BIN)/pytest

lint:     ## check style, import order and security rules
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format:   ## fix formatting and import order
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .
