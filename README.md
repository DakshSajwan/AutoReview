# AutoReview

A GitHub webhook bot that reviews pull requests with an LLM.

## Current Status

- Environment configuration validation (`autoreview/config.py`)
- Flask application factory (`autoreview/app.py`) with `GET /healthz`
- GitHub webhook receiver (`autoreview/webhook.py`) with `POST /webhook` (HMAC-SHA256 verification, event/action filtering, delivery deduplication) and bounded `ThreadPoolExecutor(max_workers=2)` worker stub (`autoreview/worker.py`)

## Setup

Requires Python 3.12+.

```bash
make install
cp .env.example .env
```

For local runs without external credentials, set `LLM_PROVIDER=fake` in `.env` (or in your shell environment).

## Usage

Run the server:

```bash
LLM_PROVIDER=fake make run
```

Verify health check:

```bash
curl http://127.0.0.1:8000/healthz
# {"status":"ok"}
```

Run tests and linter:

```bash
make test
make lint
```

Run with Docker Compose:

```bash
make docker-up
```

## Environment Variables

See [`.env.example`](.env.example) for all supported variables:

- `GITHUB_TOKEN`: GitHub token for reading PRs and posting reviews (required unless `LLM_PROVIDER=fake`)
- `GITHUB_WEBHOOK_SECRET`: GitHub webhook HMAC secret (required unless `LLM_PROVIDER=fake`)
- `LLM_PROVIDER`: `gemini`, `anthropic`, or `fake`
- `LLM_API_KEY`: LLM provider API key (required unless `LLM_PROVIDER=fake`)
- `LLM_MODEL`: LLM model identifier (required unless `LLM_PROVIDER=fake`)
- `DATABASE_URL`: SQLAlchemy database URL (default: `sqlite:///data/autoreview.db`)
- `MAX_FILES_PER_REVIEW`: Max files per review (default: `25`)
- `MAX_PATCH_LINES`: Max diff lines per review (default: `600`)
- `MIN_SEVERITY_TO_POST`: Minimum severity to post (default: `minor`)
- `DASHBOARD_PASSWORD`: Optional password for dashboard access
- `LOG_LEVEL`: Logging level (default: `INFO`)
