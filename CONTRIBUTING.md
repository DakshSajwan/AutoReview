# Contributing to AutoReview

Thanks for contributing to AutoReview!

## Setup

Requires Python 3.12+.

```bash
make install
cp .env.example .env
# Set LLM_PROVIDER=fake in .env for local runs without API keys
```

## Make Targets

| Command | Description |
| --- | --- |
| `make help` | List available targets and descriptions |
| `make install` | Create `.venv` and install pinned runtime and dev dependencies |
| `make run` | Run the app locally with Gunicorn (`--workers 1 --threads 4`) |
| `make seed` | Populate `data/autoreview.db` with 60 synthetic demo reviews |
| `make test` | Run the `pytest` suite |
| `make lint` | Run `ruff check` and `ruff format --check` |
| `make eval` | Run the 30-case evaluation suite and update `eval/RESULTS.md` |
| `make try-llm` | Smoke-test the configured live LLM provider against a sample diff |
| `make docker-up` | Build and start the Docker Compose stack |

## Code Style & Architecture Conventions

- **Type hints:** Use full type annotations across all modules, functions, and tests.
- **Modular design:** Keep modules small and single-purpose. Use the `create_app()` application factory with no hidden global state.
- **Configuration & secrets:** Read all runtime configuration from environment variables via `autoreview/config.py`. Never hardcode or log secrets, and verify against official SDK docs before changing external client calls.
- **Resilience:** Every external call (GitHub, LLM) must enforce timeouts, bounded retries with backoff, and clear, secret-redacted error messages.
- **Comments:** Keep comments short and explain non-obvious *why* decisions rather than restating code.
- **Dependencies:** Pin exact versions in `requirements.txt` and `requirements-dev.txt`, and justify any new dependency in your PR.
- **Documentation:** Update `README.md` and `docs/` whenever user-facing behavior or configuration changes.

## Running Tests & Evaluation

```bash
make test
.venv/bin/pytest --cov=autoreview --cov-report=term-missing
make lint
make eval
```

## Adding an Evaluation Case

1. Create a new JSON file in `eval/dataset/` (for example, `31_py_example.json`) matching the schema in [`eval/dataset/README.md`](eval/dataset/README.md):
   - `id`, `filename`, `language`, `smell_type`, `patch` (unified diff with valid `@@` hunk headers), and `expected_findings` (`line_start`, `line_end`, `category_group`, `description`; use `[]` for clean cases).
2. Run `make test` to verify dataset schema and diff line validity, then run `make eval` to refresh `eval/RESULTS.md`.

## Adding an LLM Provider

1. Create a new module in `autoreview/llm/` implementing `LLMClient` (`review_file()`), returning a validated `ReviewResult` (use `parse_with_repair()` from `autoreview/llm/base.py`), setting `last_raw_response`, `last_validation_error`, and `last_model_used`, and applying timeouts + bounded retries.
2. Register the provider name in `LLMProvider` (`autoreview/config.py`) and wire it inside `create_llm_client()` (`autoreview/llm/factory.py`).
3. Update `.env.example`, `README.md`, and unit tests in `tests/test_llm.py`.
