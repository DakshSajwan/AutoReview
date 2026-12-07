PYTHON ?= python3.12
VENV ?= .venv
PYTHON_VENV := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
PYTEST := $(VENV)/bin/pytest
RUFF := $(VENV)/bin/ruff
GUNICORN := $(VENV)/bin/gunicorn

.PHONY: install run test lint eval docker-up try-llm seed

install:
	@test -d $(VENV) || $(PYTHON) -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt -r requirements-dev.txt

run:
	@$(PYTHON_VENV) -c 'import os; from pathlib import Path; from scripts.try_llm import parse_dotenv; env = {**parse_dotenv(Path(".env")), **os.environ}; os.execvpe("$(GUNICORN)", ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "autoreview.app:create_app()"], env)'

test:
	$(PYTEST)

lint:
	$(RUFF) check .
	$(RUFF) format --check .

eval:
	$(PYTHON_VENV) eval/run_eval.py

docker-up:
	docker compose up --build

try-llm:
	$(PYTHON_VENV) scripts/try_llm.py

seed:
	$(PYTHON_VENV) scripts/seed_demo.py
