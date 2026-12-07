# AutoReview Architecture & Design Decisions

This document explains the core architectural choices in AutoReview and the operational tradeoffs behind them.

## Request & Review Flow

1. GitHub sends a `pull_request` webhook event to `POST /webhook` (`autoreview/webhook.py`).
2. AutoReview validates webhook configuration (`503` if missing), verifies the `X-Hub-Signature-256` HMAC-SHA256 signature (`401` if invalid), parses and filters the event (`ping`, non-`pull_request`, bot senders, drafts, unsupported actions), and checks `DeliveryDeduplicator`.
3. Accepted deliveries are wrapped in a `ReviewJob`, submitted to `ReviewWorker` (`autoreview/worker.py`), and acknowledged immediately with `202 Accepted`.
4. The background worker checks `head_sha` idempotency in SQLite, fetches PR files from GitHub (`autoreview/github_client.py`), parses and filters patches (`autoreview/diff_parser.py`), invokes the configured LLM client concurrently per file (`autoreview/reviewer.py`, `autoreview/llm/`), posts the summary + inline comments to GitHub, and persists the outcome and findings to SQLite (`autoreview/storage.py`).
5. The web dashboard (`autoreview/dashboard/`) reads aggregated metrics and review details directly from SQLite.

---

## Key Design Decisions

### 1. Why return `202 Accepted` immediately and process asynchronously

GitHub enforces a strict ~10-second timeout on webhook deliveries. A single pull request review involves paginated GitHub API fetches, bounded-retry LLM calls across up to `MAX_FILES_PER_REVIEW` files, schema repair retries if JSON validation fails, and posting the final review back to GitHub—all of which routinely exceed 10 seconds.

- **Fast HTTP boundary:** `POST /webhook` performs only cheap in-memory work (HMAC verification, JSON schema validation, event filtering, and deduplication) before returning `202 Accepted`.
- **Bounded background execution:** `ReviewWorker` wraps a `ThreadPoolExecutor(max_workers=2)` so a burst of webhook deliveries cannot spawn unbounded threads or exhaust memory.
- **Idempotency across retries:** Before invoking the LLM, `process_review_job` checks `storage.has_successful_review(repo, pr_number, head_sha)` so duplicate deliveries for the same commit SHA do not trigger redundant LLM cost or duplicate GitHub reviews.

### 2. Why verify `X-Hub-Signature-256` with constant-time HMAC

Every request to `POST /webhook` is verified before any JSON parsing occurs (`autoreview/webhook.py:verify_signature`):

- **Raw body authentication:** The HMAC-SHA256 digest is computed over the exact raw request bytes (`request.get_data(cache=False, as_text=False)`), preventing parser discrepancies or malformed JSON payloads from executing before authentication.
- **Constant-time comparison:** `hmac.compare_digest` prevents timing side-channel attacks against the webhook secret.
- **Fail-closed configuration:** Empty or unset `GITHUB_WEBHOOK_SECRET` values are rejected (`503` at the endpoint, `False` in `verify_signature`) so a misconfigured deployment can never accept unsigned or forged payloads.

### 3. Why filter findings to valid right-side diff lines

GitHub's Pull Request Review API (`POST /repos/{owner}/{repo}/pulls/{number}/reviews`) rejects inline review comments with `422 Unprocessable Entity` whenever a comment's `line` does not exist on the right (`new`) side of a diff hunk (for example, unchanged lines outside a hunk, deleted `-` lines, or hallucinated line numbers).

- **Accurate line mapping:** `parse_patch()` (`autoreview/diff_parser.py`) tracks new-side line numbers across `+` and context (` `) lines while skipping `-` lines and `\ No newline at end of file` markers, building `valid_lines` and annotating each line with its exact number in the LLM prompt.
- **Post-processing guard:** `review_pr_files()` (`autoreview/reviewer.py`) drops findings whose `line` is not in `valid_lines` before constructing `ReviewComment` objects.
- **Graceful 422 fallback:** As a second line of defense, `GitHubClient.post_review()` catches `422` errors referencing invalid comment lines/paths, moves those comments into the review summary body, and retries posting so findings are never silently lost.

### 4. Why run a single Gunicorn worker (`--workers 1 --threads 4`)

AutoReview intentionally runs Gunicorn with `--workers 1 --threads 4` (`Dockerfile`):

- **In-process job queue:** `ReviewWorker` manages an in-process `ThreadPoolExecutor` attached to `app.extensions["autoreview_worker"]`.
- **In-process delivery deduplication:** `DeliveryDeduplicator` maintains a bounded thread-safe `OrderedDict` of seen `X-GitHub-Delivery` IDs in `app.extensions["autoreview_dedup"]`. Multiple worker processes would not share this cache and would spin up redundant background pools.
- **SQLite concurrency:** Running a single process alongside SQLite WAL mode (`PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`) eliminates multi-process write lock contention while 4 `gthread` threads handle concurrent HTTP requests for `/webhook`, `/healthz`, and the dashboard.

If horizontal multi-process scaling is ever required, `ReviewWorker` and `DeliveryDeduplicator` would need to move to an external broker/store (such as Redis + Celery/RQ) and SQLite would be replaced by PostgreSQL.
