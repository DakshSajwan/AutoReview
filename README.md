# AutoReview

A GitHub webhook bot that reviews pull requests with an LLM.

## Current Status

- Environment configuration validation (`autoreview/config.py`)
- Flask application factory (`autoreview/app.py`) with `GET /healthz`
- GitHub webhook receiver (`autoreview/webhook.py`) with `POST /webhook` (HMAC-SHA256 verification, event/action filtering, delivery deduplication) and bounded `ThreadPoolExecutor(max_workers=2)` worker (`autoreview/worker.py`)
- GitHub REST client (`autoreview/github_client.py`) with paginated PR file fetching, review posting, `Retry-After` / exponential backoff retries, and 422 invalid-line fallback
- Unified diff parser and file filter (`autoreview/diff_parser.py`) mapping right-side line numbers, annotating patches for LLM prompts, and skipping lockfiles, binaries, vendored/generated paths, deleted files, and oversized diffs
- Structured review schemas (`autoreview/models.py`), prompt-injection-hardened review prompts (`autoreview/prompts.py`), and LLM client layer (`autoreview/llm/` with `FakeLLM`, `GeminiLLM` via `google-genai` Interactions API with jittered retries + optional fallback model, and `create_llm_client` factory)
- PR review orchestrator (`autoreview/reviewer.py`) with bounded concurrent per-file LLM execution, right-side line filtering, severity thresholding, same-line deduplication, severity/file/line sorting, 30-comment inline cap with overflow in the summary, emoji/collapsible suggestion formatting, and model/duration footers
- Background review pipeline (`autoreview/worker.py`) connecting GitHub PR file fetching, LLM review, `head_sha` idempotency, review posting, and uncaught-exception isolation
- SQLAlchemy 2.0 SQLite persistence (`autoreview/storage.py`) with auto-created data directory, WAL mode, `reviews`/`findings` tables, and dashboard aggregation queries
- Web analytics dashboard (`autoreview/dashboard/`) with `GET /` (KPIs, Chart.js severity/category charts, top repos, recent reviews), `GET /review/<id>`, `GET /api/stats`, repo/date-range filters, light/dark theme, and optional HTTP Basic Auth (`DASHBOARD_PASSWORD`)
- Demo database seeder (`scripts/seed_demo.py` / `make seed`) and manual LLM smoke test (`scripts/try_llm.py` / `make try-llm`)

## Setup

Requires Python 3.12+.

```bash
make install
cp .env.example .env
```

For local runs without external credentials, set `LLM_PROVIDER=fake` in `.env` (or in your shell environment).

## Usage

Run the server (optionally seed 60 demo reviews first):

```bash
make seed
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

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GITHUB_TOKEN` | For `POST /webhook` | — | GitHub PAT or installation token (`pull_requests:write`). Optional at startup; without it the dashboard (`/`) and `/healthz` still run while `POST /webhook` returns `503`. |
| `GITHUB_WEBHOOK_SECRET` | For `POST /webhook` | — | Shared HMAC-SHA256 secret for GitHub webhook verification. Optional at startup; without it `POST /webhook` returns `503`. |
| `LLM_PROVIDER` | Yes | `gemini` (`.env.example`) | LLM backend: `gemini`, `anthropic`, or `fake`. |
| `LLM_API_KEY` | Unless `LLM_PROVIDER=fake` | — | API key for the chosen LLM provider. |
| `LLM_MODEL` | Unless `LLM_PROVIDER=fake` | `gemini-4-hydrogen` (`.env.example`) | Primary model identifier. |
| `LLM_FALLBACK_MODEL` | No | — | Optional fallback model used once if the primary model fails with `503`/`429`/timeout. |
| `DATABASE_URL` | No | `sqlite:///data/autoreview.db` | SQLAlchemy database URL. |
| `MAX_FILES_PER_REVIEW` | No | `25` | Maximum number of files reviewed per pull request. |
| `MAX_PATCH_LINES` | No | `600` | Maximum diff patch lines per file sent to the LLM. |
| `MIN_SEVERITY_TO_POST` | No | `minor` | Minimum severity threshold to post (`critical`, `major`, `minor`, `nit`, `info`). |
| `DASHBOARD_PASSWORD` | No | — | Optional HTTP Basic Auth password protecting dashboard routes (`/`, `/review/<id>`, `/api/stats`). |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
