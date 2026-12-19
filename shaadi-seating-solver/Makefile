SHELL := /bin/zsh
PYTHON ?= $(shell command -v python3.12 || echo /opt/homebrew/bin/python3.12)
SOLVER_DIR := solver
VENV := $(SOLVER_DIR)/.venv
VENV_PY := $(VENV)/bin/python
VENV_PIP := $(VENV)/bin/pip
FIXTURE ?= fixtures/wedding_400.json

.PHONY: setup test lint check solve build-solver sandbox

setup:
	@if [ ! -d "$(VENV)" ]; then "$(PYTHON)" -m venv "$(VENV)"; fi
	"$(VENV_PIP)" install --upgrade pip
	"$(VENV_PIP)" install -r "$(SOLVER_DIR)/requirements-dev.txt"
	@if [ -f package.json ]; then npm install; fi

test:
	cd "$(SOLVER_DIR)" && .venv/bin/pytest

lint:
	cd "$(SOLVER_DIR)" && .venv/bin/ruff check seating application.py service.py workflow.py handlers tests ../scripts/smoke_test_solver.py
	cd "$(SOLVER_DIR)" && .venv/bin/mypy --strict seating application.py service.py workflow.py handlers ../scripts/smoke_test_solver.py
	@if [ -f package.json ]; then npm run lint; else echo "No package.json yet; skipping TS lint"; fi

check: lint test

solve:
	@if [ ! -f "$(SOLVER_DIR)/seating/cli.py" ]; then echo "CLI not implemented yet (scheduled for P1-9)."; exit 1; fi
	cd "$(SOLVER_DIR)" && .venv/bin/python -m seating.cli solve "../$(FIXTURE)"

build-solver:
	@if [ ! -f scripts/build_solver.sh ]; then echo "scripts/build_solver.sh not implemented yet (scheduled for P0-3/P2-1)."; exit 1; fi
	bash scripts/build_solver.sh

sandbox:
	npx ampx sandbox
