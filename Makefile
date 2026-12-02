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
	@if [ -f .env ]; then set -a && . ./.env && set +a; fi && $(GUNICORN) --bind 0.0.0.0:8000 "autoreview.app:create_app()"

test:
	$(PYTEST)

lint:
	$(RUFF) check .
	$(RUFF) format --check .

eval:
	@echo "Evaluation suite is not implemented yet."

docker-up:
	docker compose up --build

try-llm:
	$(PYTHON_VENV) scripts/try_llm.py

seed:
	$(PYTHON_VENV) scripts/seed_demo.py
