# AutoReview

Automated GitHub pull request code reviews powered by LLMs, with a built-in analytics dashboard and evaluation harness.

[![CI](https://img.shields.io/badge/CI-GitHub_Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

---

## Screenshots & Demo Preview

> Replace these placeholders with captured screenshots or GIFs after running the demo.

| Pull Request Review (Inline Comments & Summary) | Analytics Dashboard (`/`) |
| --- | --- |
| *Screenshot / GIF placeholder: inline severity-badged comment with collapsible `<details>` suggestion and PR summary footer* | *Screenshot / GIF placeholder: KPI cards, stacked severity chart, category doughnut chart, and recent reviews table* |

---

## Architecture

```mermaid
flowchart LR
    GH[GitHub Pull Request Event] -->|POST /webhook| WH[Webhook Receiver<br/>HMAC-SHA256 + Dedup]
    WH -->|202 Accepted| GH
    WH -->|ReviewJob| Q[ReviewWorker Queue<br/>ThreadPoolExecutor]
    Q -->|Fetch PR Files| GHAPI[GitHub REST Client<br/>Pagination + Retries]
    Q -->|Parse & Filter Hunks| DP[Diff Parser<br/>Right-Side Line Map]
    DP -->|Annotated Patches| REV[PR Reviewer<br/>Concurrency + Dedup]
    REV -->|UNTRUSTED_DIFF Prompt| LLM[LLM Client<br/>Gemini / FakeLLM]
    LLM -->|Validated JSON Findings| REV
    REV -->|Summary + Inline Comments| GHAPI
    REV -->|Outcome + Findings| DB[(SQLite WAL<br/>SQLAlchemy 2.0)]
    DB --> DASH[Web Dashboard<br/>/ & /api/stats]
```

See [docs/architecture.md](docs/architecture.md) for detailed design rationale (async `202` handling, HMAC verification, right-side line filtering, and single-worker Gunicorn tradeoffs).

---

## Features

- **Verified Webhook Ingestion (`POST /webhook`)**: Validates `X-Hub-Signature-256` with constant-time HMAC-SHA256 before JSON parsing, filters `ping`/bot/draft/unsupported PR actions, and deduplicates `X-GitHub-Delivery` IDs.
- **Smart Unified Diff Parser**: Maps exact right-side (`new`) line numbers, annotates diffs for LLM accuracy, and automatically skips lockfiles, binaries, vendored/minified assets, deleted files, and oversized patches.
- **Hardened LLM Review Pipeline**: Wraps diffs in `<UNTRUSTED_DIFF>` delimiters, enforces Pydantic v2 structured output with JSON repair, retries `429`/`503`/timeouts with exponential jitter, and supports an optional fallback model (`LLM_FALLBACK_MODEL`).
- **Actionable Post-Processing**: Filters findings to valid diff lines and `MIN_SEVERITY_TO_POST`, deduplicates overlapping same-line issues, caps inline comments at 30 (moving overflow into the summary), and gracefully falls back on GitHub `422` invalid-line responses.
- **SQLite Persistence & Idempotency**: Stores reviews and findings in SQLite (WAL mode) via SQLAlchemy 2.0 and skips redundant reviews for already-reviewed `(repo, pr_number, head_sha)` tuples.
- **Analytics Dashboard**: Serves KPIs, Chart.js severity/category charts, repository and date-range filters (`7`/`30`/`90` days), review detail pages (`/review/<id>`), light/dark theme toggle, and optional HTTP Basic Auth.
- **Keyless Demo Mode & Evaluation Harness**: Includes `LLM_PROVIDER=fake`, a 60-review demo seeder (`make seed`), and a 30-case evaluation suite (`make eval`).

---

## Quick Start (Demo Mode, No Keys)

Requires Python 3.12+.

```bash
# 1. Create virtualenv and install pinned dependencies
make install

# 2. Seed 60 realistic demo reviews into data/autoreview.db
make seed

# 3. Start the server in fake LLM mode (no API keys or GitHub token required)
LLM_PROVIDER=fake make run
```

Verify the running service:

```bash
curl http://127.0.0.1:8000/healthz
# {"status":"ok"}
```

Open the dashboard at [http://127.0.0.1:8000](http://127.0.0.1:8000).

### Running with Docker Compose

```bash
cp .env.example .env
# Set LLM_PROVIDER=fake in .env to run without API keys
make docker-up
```

Docker Compose builds a multi-stage non-root `python:3.12-slim` image, runs `gunicorn` with `--workers 1 --threads 4` on port `8000`, checks `/healthz`, and persists SQLite data in the `autoreview_data` named volume mounted at `/app/data`.

---

## Real Setup (GitHub Integration)

### 1. Create a GitHub Token

Generate either:
- A **Fine-grained Personal Access Token** scoped to the target repositories with:
  - **Pull requests**: `Read and write`
  - **Metadata**: `Read-only` (auto-selected)
- Or a **GitHub App installation token** with `pull_requests: write` permission.

### 2. Configure `.env`

```bash
cp .env.example .env
```

Fill in `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET` (generate a strong secret, e.g. `openssl rand -hex 32`), `LLM_PROVIDER=gemini`, `LLM_API_KEY`, and `LLM_MODEL`.

### 3. Expose Local Server with ngrok (for Local Testing)

```bash
make run
# In another terminal:
ngrok http 8000
```

### 4. Configure the GitHub Webhook

In your GitHub repository under **Settings → Webhooks → Add webhook**:
- **Payload URL**: `https://<your-domain-or-ngrok-id>/webhook`
- **Content type**: `application/json`
- **Secret**: the exact value of `GITHUB_WEBHOOK_SECRET`
- **Which events?**: Select **Let me select individual events** → check **Pull requests**

Open or update a non-draft pull request to trigger a review.

---

## Configuration

All configuration is loaded from environment variables (see [`.env.example`](.env.example)):

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GITHUB_TOKEN` | For `POST /webhook` | — | GitHub PAT or installation token (`pull_requests:write`). Optional at startup; `/healthz` and `/` still run while `POST /webhook` returns `503`. |
| `GITHUB_WEBHOOK_SECRET` | For `POST /webhook` | — | Shared HMAC-SHA256 secret for GitHub webhook verification. Optional at startup; without it `POST /webhook` returns `503`. |
| `LLM_PROVIDER` | Yes | `gemini` (`.env.example`) | LLM backend: `gemini`, `anthropic`, or `fake`. |
| `LLM_API_KEY` | Unless `LLM_PROVIDER=fake` | — | API key for the chosen LLM provider. |
| `LLM_MODEL` | Unless `LLM_PROVIDER=fake` | `gemini-4-hydrogen` (`.env.example`) | Primary model identifier. |
| `LLM_FALLBACK_MODEL` | No | — | Optional fallback model tried once if the primary model fails with `503`/`429`/timeout. |
| `DATABASE_URL` | No | `sqlite:///data/autoreview.db` | SQLAlchemy database URL. |
| `MAX_FILES_PER_REVIEW` | No | `25` | Maximum number of files reviewed per pull request. |
| `MAX_PATCH_LINES` | No | `600` | Maximum diff patch lines per file sent to the LLM. |
| `MIN_SEVERITY_TO_POST` | No | `minor` | Minimum severity threshold to post (`critical`, `major`, `minor`, `nit`, `info`). |
| `DASHBOARD_PASSWORD` | No | — | Optional HTTP Basic Auth password protecting dashboard routes (`/`, `/review/<id>`, `/api/stats`). |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |

---

## Evaluation

AutoReview includes a 30-case labeled evaluation harness ([eval/run_eval.py](eval/run_eval.py)) covering 14 real code smell categories across Python and JavaScript plus 8 clean cases to measure false positives. Matches count when a finding lands within `±2` lines and in the same category group.

Run the suite (uses `.env` when configured, or `fake` mode when unset):

```bash
make eval
```

### Latest Results (`gemini` / `gemini-3.5-flash-lite`, from [`eval/RESULTS.md`](eval/RESULTS.md))

| Metric | Value |
| --- | --- |
| Recall (`detected / expected`) | `19/22 (86.4%)` |
| Precision (`matched / all`) | `19/25 (76.0%)` |
| False positives on clean cases | `0 finding(s)` across `0/8` clean cases |
| Average latency | `5349.4 ms` |

| Category Group | Detected | Expected | Recall |
| --- | ---: | ---: | ---: |
| `security` | 5 | 5 | 100.0% |
| `error_handling` | 4 | 4 | 100.0% |
| `bug` | 4 | 4 | 100.0% |
| `performance` | 3 | 4 | 75.0% |
| `maintainability` | 3 | 5 | 60.0% |

---

## Security

- **Webhook Signature Verification**: Every `POST /webhook` request validates `X-Hub-Signature-256` against the raw request bytes using `hmac.compare_digest` prior to JSON parsing; empty or missing secrets fail closed (`503` / `401`).
- **Secrets Handling**: Credentials live exclusively in environment variables, are marked `repr=False` with `hide_input_in_errors=True` in Pydantic `AppConfig`, and are scrubbed from persisted/logged errors via `_redact_secrets()`. `.env` is excluded from Git and Docker build contexts.
- **Prompt-Injection Defense**: Untrusted repository diffs are enclosed in `<UNTRUSTED_DIFF>` delimiters with explicit system instructions treating embedded code comments and string literals strictly as inert data, validated against strict Pydantic schemas.
- **Dashboard Authentication**: Set `DASHBOARD_PASSWORD` to require HTTP Basic Auth (`hmac.compare_digest`) on `/`, `/review/<id>`, and `/api/stats`.

---

## Development

```bash
make test                                              # Run pytest suite
.venv/bin/pytest --cov=autoreview --cov-report=term-missing  # Run with coverage
make lint                                              # Run ruff check & format check
make try-llm                                           # Smoke-test real LLM on sample diff
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

---

## Limitations

- **Single-Worker Concurrency Model**: `ReviewWorker` and `DeliveryDeduplicator` are in-process, so Gunicorn must run with `--workers 1` (scaled via `--threads`).
- **SQLite Storage**: Suited for single-node deployments; high-volume multi-instance deployments would need an external database and job queue.
- **Diff-Only Context**: Reviews inspect changed hunks per file rather than full cross-repository call graphs or symbol definitions.
- **Provider Support**: `gemini` and `fake` are implemented; `anthropic` is currently a stub (`NotImplementedError`).

## Roadmap

- Implement the `anthropic` LLM provider behind `create_llm_client()`.
- Support per-repository configuration files (`.autoreview.yml`) for custom ignore paths and severity rules.
- Add GitHub App JWT authentication with automatic installation token refresh.
- Provide optional Redis/PostgreSQL backends for multi-worker horizontal scaling.

## License

Released under the [MIT License](LICENSE).
