# Contributing to AutoReview

Thanks for contributing to AutoReview!

## Development Setup

Requires Python 3.12+.

```bash
make install
cp .env.example .env
# Set LLM_PROVIDER=fake in .env for local development without API keys
```

## Checks Before Opening a PR

Run the test suite with coverage and the linter/formatter:

```bash
.venv/bin/pytest --cov=autoreview --cov-report=term-missing
make lint
```

If you modify prompts, diff parsing, or LLM post-processing, run the evaluation harness as well:

```bash
make eval
```

## Guidelines

- Add type hints to all new functions, methods, and classes.
- Keep modules small, single-purpose, and free of hidden global state (use `create_app()` and `AppConfig`).
- Write unit tests for every new module or behavior change.
- Never commit secrets, `.env`, or local SQLite database files.
- Update `README.md` or `docs/` when adding configuration options or architectural changes.
