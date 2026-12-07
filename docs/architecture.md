# AutoReview Architecture & Design Decisions

This document explains AutoReview's request lifecycle and the reasoning behind its key architectural tradeoffs.

## End-to-End Request Flow

1. GitHub delivers a `pull_request` webhook event to `POST /webhook` (`autoreview/webhook.py`).
2. The handler checks webhook configuration (`503` if missing), verifies `X-Hub-Signature-256` (`401` if missing/invalid), validates headers and JSON payload (`400` on malformed input), filters non-actionable events (`202` ignored), and checks `DeliveryDeduplicator` (`202` duplicate).
3. Accepted deliveries are enqueued as a `ReviewJob` on `ReviewWorker` (`autoreview/worker.py`), and the HTTP handler immediately returns `202 Accepted`.
4. The background worker checks `head_sha` idempotency in SQLite, fetches PR files via `GitHubClient` (`autoreview/github_client.py`), parses/filters patches (`autoreview/diff_parser.py`), invokes the LLM concurrently per file (`autoreview/reviewer.py`, `autoreview/llm/`), posts the summary and inline comments to GitHub, and persists the review record and findings to SQLite (`autoreview/storage.py`).
5. The web dashboard (`autoreview/dashboard/`) serves analytics and review details directly from SQLite.

---

## Design Decisions

### 1. Return `202 Accepted` and process asynchronously

GitHub enforces an HTTP timeout (~10 seconds) on webhook deliveries. A review routinely takes longer because it performs paginated GitHub file fetches, per-file LLM inference with retries, optional JSON repair, and a review submission request.

- **Non-blocking ingestion:** `POST /webhook` performs only in-memory HMAC verification, Pydantic payload validation, filtering, and deduplication before returning `202 Accepted`.
- **Bounded concurrency:** `ReviewWorker` wraps a `ThreadPoolExecutor(max_workers=2)` so webhook bursts cannot spawn unbounded threads.
- **Exception isolation:** Background failures are caught, secret-redacted, logged, and persisted with `status="failed"` rather than crashing worker threads.

### 2. Constant-time HMAC-SHA256 verification before JSON parsing

`verify_signature()` (`autoreview/webhook.py`) authenticates every `POST /webhook` request before parsing JSON:

- **Raw body bytes:** The digest is computed over `request.get_data(cache=False, as_text=False)` so malformed payloads or parser differences cannot execute unauthenticated code paths.
- **Timing-attack resistance:** `hmac.compare_digest` compares the expected `sha256=<hex>` signature in constant time.
- **Fail-closed defaults:** If `GITHUB_WEBHOOK_SECRET` is empty or unset, `verify_signature()` always returns `False` and `handle_webhook()` returns `503` so misconfigured deployments never accept forged requests.

### 3. Filter findings to valid right-side diff lines

GitHub's Pull Request Review API rejects inline comments with `422 Unprocessable Entity` if `line` is not part of the diff's right (`new`) side (such as unchanged lines outside hunks, deleted `-` lines, or hallucinated line numbers).

- **Exact right-side mapping:** `parse_patch()` (`autoreview/diff_parser.py`) tracks new-side line numbers for `+` and context (` `) lines while ignoring `-` lines and `\ No newline at end of file` markers, annotating each prompt line with its exact line number and recording `valid_lines`.
- **Pre-post filtering:** `review_pr_files()` (`autoreview/reviewer.py`) drops any finding whose `line` is absent from `valid_lines`.
- **Graceful `422` fallback:** If GitHub still returns `422` for an inline comment, `GitHubClient.post_review()` extracts the offending comment indices (or falls back to moving all inline comments if indices are omitted), appends them to the review summary body, and retries so findings are not lost.

### 4. Dual idempotency by delivery ID and `head_sha`

Webhook retries and duplicate PR events can arrive for the same change:

- **Delivery-level deduplication:** `DeliveryDeduplicator` (`autoreview/webhook.py`) keeps a thread-safe, bounded `OrderedDict` (default 10,000 entries) of seen `X-GitHub-Delivery` UUIDs so exact GitHub redeliveries return `202` (`{"msg": "duplicate"}`) without enqueuing work.
- **Commit-level idempotency:** Before calling GitHub or the LLM, `process_review_job()` (`autoreview/worker.py`) queries `storage.has_successful_review(repo, pr_number, head_sha)`. Duplicate deliveries or re-triggered webhooks for an already-reviewed commit SHA are skipped cleanly without incurring duplicate LLM costs or posting duplicate PR reviews.

### 5. Retry and fallback strategy

Both external clients enforce explicit timeouts and bounded retries:

- **GitHub REST API (`autoreview/github_client.py`):** Uses a `20s` default timeout and up to `3` retries on `429`, primary/secondary `403` rate limits, `5xx` responses, and `httpx` transport/timeout errors, honoring `Retry-After` (seconds or HTTP-date) when present and falling back to exponential backoff (`backoff_base * 2**attempt`).
- **Gemini LLM (`autoreview/llm/gemini.py`):** Uses a `30s` default timeout (with SDK-internal retries disabled) and retries `429`, `5xx`, and timeouts with `Retry-After` or exponential backoff plus uniform jitter. Auth (`401`/`403`) and unknown-model (`404`) errors fail immediately.
- **Fallback model:** When primary retries are exhausted due to overload/rate-limit/timeout and `LLM_FALLBACK_MODEL` is set, `GeminiLLM` makes one attempt against `LLM_FALLBACK_MODEL`.
- **Schema repair:** `parse_with_repair()` (`autoreview/llm/base.py`) strips markdown fences and runs one repair attempt with `build_repair_prompt()` if the model output fails `ReviewResult` Pydantic validation.

### 6. Single Gunicorn worker with a thread pool

Production runs Gunicorn with `--workers 1 --threads 4` (`Dockerfile`, `Makefile`):

- `ReviewWorker` (in-process `ThreadPoolExecutor`) and `DeliveryDeduplicator` (in-process `OrderedDict`) live on `app.extensions` inside a single Python process.
- Multiple Gunicorn worker processes would duplicate thread pools, split the deduplication cache across processes, and increase SQLite write lock contention.
- One process with `4` `gthread` threads serves concurrent `/webhook`, `/healthz`, and dashboard requests while SQLite WAL mode (`PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`) enables concurrent dashboard reads alongside background worker writes.
