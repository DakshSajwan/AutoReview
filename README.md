# AutoReview

A GitHub webhook bot that reviews pull requests with an LLM and tracks findings in a web analytics dashboard.

[![CI](https://img.shields.io/badge/CI-GitHub_Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

---

## Features

- **Verified Webhook Receiver (`autoreview/webhook.py`)**: Authenticates `POST /webhook` requests with constant-time HMAC-SHA256 (`X-Hub-Signature-256`), handles `ping`, ignores bot/draft/unsupported events, and deduplicates `X-GitHub-Delivery` IDs.
- **Unified Diff Parser & File Filter (`autoreview/diff_parser.py`)**: Maps exact right-side (`new`) line numbers, annotates hunks for LLM prompts, and skips deleted files, lockfiles, binaries, minified/source-map files, and generated/vendored directories (`node_modules`, `dist`, `build`, `vendor`, `.venv`, `venv`, `__pycache__`, `.next`, `coverage`).
- **Concurrent PR Review Pipeline (`autoreview/reviewer.py`, `autoreview/worker.py`)**: Processes accepted webhooks asynchronously in a bounded `ThreadPoolExecutor(max_workers=2)`, reviews up to `MAX_FILES_PER_REVIEW` files concurrently, enforces `head_sha` idempotency, filters to valid diff lines and `MIN_SEVERITY_TO_POST`, deduplicates overlapping same-line findings, and caps inline comments at `30` (moving overflow into the summary body).
- **LLM Clients & Reliability (`autoreview/llm/`)**: Supports `GeminiLLM` (via `google-genai` Interactions API with `Retry-After` / jittered exponential backoff, optional `LLM_FALLBACK_MODEL`, and single-retry JSON schema repair) and `FakeLLM` for keyless local demos and tests.
- **GitHub REST Client (`autoreview/github_client.py`)**: Fetches paginated PR files, retries `429`/rate-limited `403`/`5xx`/network timeouts with `Retry-After` or exponential backoff, and falls back to appending dropped inline comments into the review summary if GitHub returns `422`.
- **SQLite Persistence & Analytics Dashboard (`autoreview/storage.py`, `autoreview/dashboard/`)**: Persists reviews and findings in SQLite (WAL mode via SQLAlchemy 2.0) and serves `/`, `/review/<id>`, `/api/stats`, and `/healthz` with KPI cards, Chart.js severity/category charts, repo and date-range (`7`/`30`/`90` day) filters, light/dark theme toggle, a `Demo data` badge when seeded rows are present, and optional HTTP Basic Auth.
- **Evaluation Harness & Demo Tooling (`eval/`, `scripts/`)**: Includes a 30-case labeled evaluation suite (`eval/run_eval.py`), a 60-review synthetic database seeder (`scripts/seed_demo.py`), and a live LLM smoke-test script (`scripts/try_llm.py`).

---

## Screenshots

Add screenshots to `docs/images/` using the exact file names below:

| File Name | Description |
| --- | --- |
| `docs/images/pr-review.png` | GitHub pull request review showing severity-badged inline comment, collapsible suggestion, and PR summary footer |
| `docs/images/dashboard-overview.png` | Main dashboard (`/`) showing KPI cards, stacked severity bar chart, category doughnut chart, and recent reviews table |
| `docs/images/dashboard-review-detail.png` | Review detail page (`/review/<id>`) showing grouped per-file findings and metadata |

![Pull Request Review](docs/images/pr-review.png)

![Dashboard Overview](docs/images/dashboard-overview.png)

![Dashboard Review Detail](docs/images/dashboard-review-detail.png)

---

## Architecture

```mermaid
flowchart LR
    GH[GitHub Pull Request] -->|POST /webhook| WH[autoreview/webhook.py<br/>HMAC-SHA256 + Dedup]
    WH -->|202 Accepted| GH
    WH -->|ReviewJob| WK[autoreview/worker.py<br/>ReviewWorker ThreadPool]
    WK -->|get_pr_files| GC[autoreview/github_client.py<br/>GitHub REST Client]
    WK -->|review_pr_files| RV[autoreview/reviewer.py<br/>Orchestrator + Post-Processing]
    RV -->|filter_and_parse_files| DP[autoreview/diff_parser.py<br/>Right-Side Line Map]
    RV -->|build_review_prompt| PR[autoreview/prompts.py<br/>UNTRUSTED_DIFF Prompt]
    PR --> LLM[autoreview/llm/<br/>GeminiLLM / FakeLLM]
    LLM -->|ReviewResult JSON| RV
    RV -->|post_review| GC
    WK -->|save_review| ST[autoreview/storage.py<br/>SQLAlchemy 2.0 + SQLite WAL]
    ST --> DB[(data/autoreview.db)]
    DB --> DASH[autoreview/dashboard/<br/>Flask Blueprint + Chart.js]
```

See [docs/architecture.md](docs/architecture.md) for design decisions (async `202` handling, HMAC verification, valid diff-line filtering, dual idempotency, retry/fallback strategy, and single-worker Gunicorn).

---

## Quick Start (Demo Mode, No Keys)

Requires Python 3.12+.

```bash
# 1. Create .venv and install pinned dependencies
make install

# 2. Seed 60 synthetic demo reviews into data/autoreview.db (tagged as model "demo-model")
make seed

# 3. Start the server in keyless fake LLM mode
LLM_PROVIDER=fake make run
```

Verify the health endpoint and open the dashboard:

```bash
curl http://127.0.0.1:8000/healthz
# {"status":"ok"}
```

Visit [http://127.0.0.1:8000](http://127.0.0.1:8000) to browse the seeded dashboard (marked with the **Demo data** badge).

---

## Real Setup

### 1. GitHub Token Permissions

Create either:
- A **Fine-grained Personal Access Token** scoped to target repositories with **Pull requests: Read and write** (plus automatic **Metadata: Read-only**), or
- A **GitHub App installation token** with `pull_requests: write` permission.

### 2. Configure Environment Variables

```bash
cp .env.example .env
```

Set `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET` (for example `openssl rand -hex 32`), `LLM_PROVIDER=gemini`, `LLM_API_KEY`, and `LLM_MODEL` in `.env`.

### 3. Expose Locally with ngrok

```bash
make run
# In a second terminal:
ngrok http 8000
```

### 4. Configure the GitHub Webhook

In your repository under **Settings → Webhooks → Add webhook**:
- **Payload URL**: `https://<your-host-or-ngrok-domain>/webhook`
- **Content type**: `application/json`
- **Secret**: matching `GITHUB_WEBHOOK_SECRET`
- **Events**: select **Let me select individual events** → **Pull requests**

You can verify your live LLM configuration against a sample diff before triggering a PR:

```bash
make try-llm
```

### 5. Run with Docker

```bash
cp .env.example .env
# Edit .env (or set LLM_PROVIDER=fake for keyless demo mode)
make docker-up
```

The [Dockerfile](Dockerfile) builds a multi-stage non-root `python:3.12-slim` image running Gunicorn (`--workers 1 --threads 4` on port `8000`, access logs to stdout, `/healthz` healthcheck). [docker-compose.yml](docker-compose.yml) mounts the `autoreview_data` named volume at `/app/data` so SQLite persists across restarts (`restart: unless-stopped`).

---

## Configuration

All configuration is loaded and validated from environment variables in [`autoreview/config.py`](autoreview/config.py) (see [`.env.example`](.env.example)):

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GITHUB_TOKEN` | For `POST /webhook` | `""` | GitHub PAT or installation token (`pull_requests:write`). Optional at startup; `/healthz` and `/` run while `POST /webhook` returns `503`. |
| `GITHUB_WEBHOOK_SECRET` | For `POST /webhook` | `""` | Shared HMAC-SHA256 webhook secret. Optional at startup; `POST /webhook` returns `503` when unset. |
| `LLM_PROVIDER` | Yes | `"gemini"` (`AppConfig`) | LLM backend: `gemini`, `anthropic`, or `fake` (`load_config` raises `ConfigError` when unset outside `testing=True`). |
| `LLM_API_KEY` | Unless `LLM_PROVIDER=fake` | `""` | API key for the configured LLM provider. |
| `LLM_MODEL` | Unless `LLM_PROVIDER=fake` | `""` (`gemini-4-hydrogen` in `.env.example`) | Primary model identifier. |
| `LLM_FALLBACK_MODEL` | No | `None` | Optional fallback model tried once if primary retries fail on `503`/`429`/timeout. |
| `DATABASE_URL` | No | `"sqlite:///data/autoreview.db"` | SQLAlchemy database URL. |
| `MAX_FILES_PER_REVIEW` | No | `25` | Maximum number of files reviewed per PR (must be `> 0`). |
| `MAX_PATCH_LINES` | No | `600` | Maximum diff patch lines per file sent to the LLM (must be `> 0`). |
| `MIN_SEVERITY_TO_POST` | No | `"minor"` | Minimum severity threshold to post (`critical`, `major`, `minor`, `nit`, `info`). |
| `DASHBOARD_PASSWORD` | No | `None` | Optional HTTP Basic Auth password protecting `/`, `/review/<id>`, and `/api/stats`. |
| `LOG_LEVEL` | No | `"INFO"` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |

---

## Webhook Flow

1. **Configuration & signature check**: `POST /webhook` returns `503` if `GITHUB_TOKEN` or `GITHUB_WEBHOOK_SECRET` is missing, then checks `X-Hub-Signature-256` against raw body bytes (`401` on mismatch/missing).
2. **Event & payload validation**: Requires `X-GitHub-Event` (`400` if missing). Responds `200` (`{"msg": "pong"}`) for `ping`, `202` (`{"msg": "ignored"}`) for non-`pull_request` events, validates `X-GitHub-Delivery` and JSON payload (`400` if malformed), and ignores bot senders, draft PRs, and actions outside `opened`, `synchronize`, `reopened`, `ready_for_review`.
3. **Deduplication & enqueue**: `DeliveryDeduplicator` drops duplicate `X-GitHub-Delivery` IDs (`202` `{"msg": "duplicate"}`); new jobs enqueue on `ReviewWorker` and return `202` (`{"msg": "accepted", "delivery_id": ...}`).
4. **Background review & persistence**: `process_review_job` checks `head_sha` idempotency in SQLite, fetches PR files, runs `review_pr_files`, posts the review to GitHub (unless all files failed), and saves the `ReviewRecord` and findings to SQLite.

---

## Severity & Category Definitions

Defined in [`autoreview/models.py`](autoreview/models.py), [`autoreview/prompts.py`](autoreview/prompts.py), and [`autoreview/reviewer.py`](autoreview/reviewer.py):

### Severities

| Severity | Inline Badge | Meaning |
| --- | --- | --- |
| `critical` | 🔴 **CRITICAL** | Security vulnerability, data loss, or crash / unhandled fatal failure |
| `major` | 🟠 **MAJOR** | Likely bug, broken edge case, or serious code smell |
| `minor` | 🟡 **MINOR** | Maintainability, readability, or non-trivial code quality improvement |
| `info` | 🔵 **INFO** | Optional suggestion or minor polish (`nit` in `MIN_SEVERITY_TO_POST` maps to `info` rank `1`) |

### Categories

`bug` · `security` · `performance` · `maintainability` · `readability` · `error_handling` · `testing` · `documentation` · `style`

---

## Evaluation

Run the 30-case labeled evaluation suite (`eval/dataset/`, 24 Python + 6 JavaScript cases, including 8 clean cases) without calling GitHub:

```bash
make eval
```

Results below are from [`eval/RESULTS.md`](eval/RESULTS.md) (`provider=gemini`, `model=gemini-3.5-flash-lite`, `min_severity=minor`, `±2` line tolerance):

| Metric | Value |
| --- | --- |
| Recall (`detected / expected`) | `19/22 (86.4%)` |
| Precision (`matched / all`) | `19/25 (76.0%)` |
| False positives on clean cases | `0 finding(s) across 0/8 clean case(s)` |
| Average latency | `5349.4 ms` |

| Category Group | Detected | Expected | Recall |
| --- | ---: | ---: | ---: |
| `security` | 5 | 5 | `100.0%` |
| `error_handling` | 4 | 4 | `100.0%` |
| `bug` | 4 | 4 | `100.0%` |
| `performance` | 3 | 4 | `75.0%` |
| `maintainability` | 3 | 5 | `60.0%` |

---

## Testing

```bash
make test                                                     # Run pytest suite
.venv/bin/pytest --cov=autoreview --cov-report=term-missing   # Run with coverage report
make lint                                                     # Run ruff check and format check
make help                                                     # List all Makefile targets
```

Utility scripts in `scripts/`:
- [`scripts/seed_demo.py`](scripts/seed_demo.py) (`make seed`): Seeds 60 synthetic reviews labeled `demo-model` into SQLite.
- [`scripts/try_llm.py`](scripts/try_llm.py) (`make try-llm`): Runs the configured live LLM provider on a sample diff and prints timing, raw output, and validated findings.

---

## Security

- **Signature Verification**: `POST /webhook` verifies `X-Hub-Signature-256` against raw request bytes using `hmac.compare_digest` before JSON parsing; empty or unset secrets fail closed (`503` / `False`).
- **Secrets Handling**: Credentials are read solely from environment variables, hidden from Pydantic errors and `repr` (`hide_input_in_errors=True`, `repr=False`), and scrubbed from persisted/logged errors via `_redact_secrets()`.
- **Prompt-Injection Defense**: Repository diffs are enclosed in `<UNTRUSTED_DIFF>...</UNTRUSTED_DIFF>` delimiters with system rules instructing the model to treat embedded comments, strings, and identifiers strictly as inert data.
- **Sanitizing LLM Output**: Model responses are parsed against strict Pydantic schemas (`ReviewResult`, `Finding` with `title` max length `80`, `line >= 1`, and fixed `Severity`/`Category` enums), filtered to valid right-side diff lines (`valid_lines`), deduplicated before posting to GitHub, and auto-escaped by Jinja2 templates in the dashboard.
- **Dashboard Access Control**: Setting `DASHBOARD_PASSWORD` enforces HTTP Basic Auth (`hmac.compare_digest`) across `/`, `/review/<id>`, and `/api/stats`.

---

## Limitations

- **Single Worker Process**: `ReviewWorker` and `DeliveryDeduplicator` are in-process, so Gunicorn must run with `--workers 1` (`DeliveryDeduplicator` state also resets on container/process restart, though `head_sha` idempotency in SQLite remains).
- **Single-Node SQLite Storage**: Suited for single-instance deployments rather than multi-node horizontal scaling.
- **Diff-Only Context**: Reviews examine changed hunks per file rather than full-repository ASTs or cross-file call graphs, and `MAX_FILES_PER_REVIEW` / `MAX_PATCH_LINES` bound large PRs.
- **Provider Coverage**: `gemini` and `fake` providers are implemented; `anthropic` raises `NotImplementedError`.

## Roadmap

- Implement the `anthropic` provider behind `create_llm_client()`.
- Support repository-level `.autoreview.yml` configuration for custom path ignores and severity overrides.
- Add GitHub App JWT authentication with automatic installation token renewal.
- Add optional external queue and database backends (Redis / PostgreSQL) for multi-worker deployments.

## License

[MIT](LICENSE)
