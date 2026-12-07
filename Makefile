PYTHON ?= python3.12
VENV ?= .venv
PYTHON_VENV := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
PYTEST := $(VENV)/bin/pytest
RUFF := $(VENV)/bin/ruff
GUNICORN := $(VENV)/bin/gunicorn

.PHONY: help install run test lint eval docker-up try-llm seed

help: ## Show available make targets
	@awk 'BEGIN {FS = ":.*## "; printf "Available targets:\n"} /^[a-zA-Z0-9_-]+:.*?## / { printf "  %-12s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

install: ## Create .venv and install pinned runtime and dev dependencies
	@test -d $(VENV) || $(PYTHON) -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt -r requirements-dev.txt

run: ## Start the AutoReview server with Gunicorn (1 worker, 4 threads)
	@$(PYTHON_VENV) -c 'import os; from pathlib import Path; from scripts.try_llm import parse_dotenv; env = {**parse_dotenv(Path(".env")), **os.environ}; os.execvpe("$(GUNICORN)", ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "autoreview.app:create_app()"], env)'

test: ## Run the pytest test suite
	$(PYTEST)

lint: ## Run ruff lint and format checks
	$(RUFF) check .
	$(RUFF) format --check .

eval: ## Run the 30-case evaluation harness and update eval/RESULTS.md
	$(PYTHON_VENV) eval/run_eval.py

docker-up: ## Build and start the Docker Compose stack
	docker compose up --build

try-llm: ## Smoke-test the configured LLM provider on a sample diff
	$(PYTHON_VENV) scripts/try_llm.py

seed: ## Seed the SQLite database with 60 synthetic demo reviews
	$(PYTHON_VENV) scripts/seed_demo.py
