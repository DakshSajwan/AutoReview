"""Populate the AutoReview SQLite database with realistic demo review data."""

from __future__ import annotations

import argparse
import os
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Allow running directly as `python scripts/seed_demo.py` without PYTHONPATH=.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from autoreview.models import Category, Finding, Severity  # noqa: E402
from autoreview.storage import ReviewRecord, SQLiteReviewStorage  # noqa: E402
from scripts.try_llm import parse_dotenv  # noqa: E402

DEFAULT_DATABASE_URL = "sqlite:///data/autoreview.db"
DEFAULT_REVIEW_COUNT = 60
DEFAULT_DAYS_SPAN = 45


@dataclass(frozen=True)
class _RepoTemplate:
    name: str
    files: tuple[str, ...]
    pr_titles: tuple[str, ...]


@dataclass(frozen=True)
class _FindingTemplate:
    severity: Severity
    category: Category
    title: str
    message: str
    suggestion: str | None


_REPOS: tuple[_RepoTemplate, ...] = (
    _RepoTemplate(
        name="acme/backend-api",
        files=(
            "src/auth/tokens.py",
            "src/db/queries.py",
            "src/api/webhooks.py",
            "src/workers/billing.py",
            "src/services/rate_limit.py",
        ),
        pr_titles=(
            "Add JWT refresh token rotation",
            "Optimize order history SQL query",
            "Implement Stripe webhook idempotency",
            "Add exponential backoff to email worker",
            "Fix race condition in session cache",
            "Refactor user permissions middleware",
            "Support bulk CSV export endpoint",
        ),
    ),
    _RepoTemplate(
        name="acme/web-dashboard",
        files=(
            "src/components/MetricsChart.tsx",
            "src/hooks/useAuthSession.ts",
            "src/api/client.ts",
            "src/pages/Settings.tsx",
            "src/utils/formatters.ts",
        ),
        pr_titles=(
            "Add dark mode chart theme support",
            "Debounce repository search filter",
            "Fix stale closure in polling hook",
            "Upgrade pagination table controls",
            "Handle 401 redirect on expired session",
            "Reduce bundle size for date helpers",
            "Add keyboard navigation to review modal",
        ),
    ),
    _RepoTemplate(
        name="acme/ml-pipeline",
        files=(
            "pipeline/ingest/loader.py",
            "pipeline/features/transforms.py",
            "pipeline/eval/metrics.py",
            "pipeline/serving/predict.py",
            "sql/daily_aggregates.sql",
        ),
        pr_titles=(
            "Vectorize feature normalization step",
            "Add schema validation before BigQuery load",
            "Fix memory leak in batch inference loop",
            "Add precision/recall drift alerting",
            "Partition daily aggregate table by event_date",
            "Cache embedding model weights on startup",
            "Handle empty partition gracefully in backfill",
        ),
    ),
)

_AUTHORS: tuple[str, ...] = ("alice", "bob", "carol", "dave", "eve")
_MODELS: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-4-hydrogen",
    "gemini-4-hydrogen",
    "gemini-3.1-flash-lite",
)

_FINDING_TEMPLATES: tuple[_FindingTemplate, ...] = (
    _FindingTemplate(
        severity=Severity.CRITICAL,
        category=Category.SECURITY,
        title="SQL query built via string interpolation",
        message=(
            "Interpolating user-controlled parameters directly into SQL opens the "
            "query to SQL injection."
        ),
        suggestion="Use bound query parameters instead of f-string interpolation.",
    ),
    _FindingTemplate(
        severity=Severity.CRITICAL,
        category=Category.SECURITY,
        title="Non-constant-time secret comparison",
        message=(
            "Using `==` to compare webhook signatures or API tokens can leak secret "
            "bytes through timing side channels."
        ),
        suggestion="Use `hmac.compare_digest(expected, actual)`.",
    ),
    _FindingTemplate(
        severity=Severity.CRITICAL,
        category=Category.BUG,
        title="Unbounded memory growth in background cache",
        message=(
            "Entries are appended to the in-memory map on every request without an "
            "eviction limit or TTL."
        ),
        suggestion="Use an OrderedDict or cachetools LRU bounded to a fixed max size.",
    ),
    _FindingTemplate(
        severity=Severity.MAJOR,
        category=Category.ERROR_HANDLING,
        title="Broad exception handler swallows failure",
        message=(
            "Catching `Exception` and returning None hides network timeouts and "
            "makes production failures silent."
        ),
        suggestion="Catch specific client exceptions and log with request context.",
    ),
    _FindingTemplate(
        severity=Severity.MAJOR,
        category=Category.PERFORMANCE,
        title="N+1 query inside request loop",
        message=(
            "Executing one database round-trip per item inside the loop scales "
            "linearly with payload size."
        ),
        suggestion="Batch the lookup using a single `WHERE id IN (...)` query.",
    ),
    _FindingTemplate(
        severity=Severity.MAJOR,
        category=Category.BUG,
        title="Possible None dereference on missing header",
        message=(
            "`.strip()` is called before verifying the optional header value is "
            "not None."
        ),
        suggestion="Guard with `(value or '').strip()` before parsing.",
    ),
    _FindingTemplate(
        severity=Severity.MAJOR,
        category=Category.TESTING,
        title="Missing regression test for retry exhaustion",
        message=(
            "The fallback branch when upstream returns consecutive 503 responses "
            "is not covered by unit tests."
        ),
        suggestion="Add a test simulating max_retries consecutive 503 responses.",
    ),
    _FindingTemplate(
        severity=Severity.MINOR,
        category=Category.MAINTAINABILITY,
        title="Duplicated validation logic across handlers",
        message=(
            "The repository and date-range parsing block appears in multiple "
            "endpoints and could drift out of sync."
        ),
        suggestion="Extract a shared `_parse_filter_params()` helper function.",
    ),
    _FindingTemplate(
        severity=Severity.MINOR,
        category=Category.READABILITY,
        title="Deeply nested conditional reduces clarity",
        message=(
            "Three nested `if` blocks can be flattened using early returns for "
            "invalid states."
        ),
        suggestion=None,
    ),
    _FindingTemplate(
        severity=Severity.MINOR,
        category=Category.MAINTAINABILITY,
        title="Unresolved TODO marker in newly added code",
        message=(
            "Track follow-up work in an issue tracker instead of leaving an "
            "open-ended TODO comment."
        ),
        suggestion=None,
    ),
    _FindingTemplate(
        severity=Severity.INFO,
        category=Category.DOCUMENTATION,
        title="Document timeout units in helper docstring",
        message=(
            "Clarify whether the `timeout` parameter expects seconds or "
            "milliseconds to avoid caller confusion."
        ),
        suggestion=None,
    ),
    _FindingTemplate(
        severity=Severity.INFO,
        category=Category.STYLE,
        title="Prefer explicit type alias for status literal",
        message=(
            "Using a shared `ReviewStatus` type alias keeps annotations concise "
            "across modules."
        ),
        suggestion=None,
    ),
)

_FAILURE_ERRORS: tuple[str, ...] = (
    "Gemini API rate limit exceeded on 'gemini-4-hydrogen' (status=429)",
    "GitHub API returned 503 after retries",
    "Gemini request to 'gemini-4-hydrogen' timed out",
)


def resolve_database_url(dotenv_path: Path | None = None) -> str:
    """Resolve DATABASE_URL from environment variables or local .env file."""
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return env_url

    resolved_dotenv = dotenv_path or (_REPO_ROOT / ".env")
    dotenv_values = parse_dotenv(resolved_dotenv)
    dotenv_url = dotenv_values.get("DATABASE_URL", "").strip()
    return dotenv_url or DEFAULT_DATABASE_URL


def build_demo_records(
    *,
    count: int = DEFAULT_REVIEW_COUNT,
    days_span: int = DEFAULT_DAYS_SPAN,
    now: datetime | None = None,
    seed: int = 20261203,
) -> list[ReviewRecord]:
    """Generate deterministic, realistic demo ReviewRecord instances."""
    if count < 1:
        raise ValueError("count must be at least 1")
    if days_span < 1:
        raise ValueError("days_span must be at least 1")

    rng = random.Random(seed)
    reference_now = now.astimezone(UTC) if now is not None else datetime.now(UTC)

    # Weight severities toward realistic PR distributions (fewer criticals).
    weighted_templates: list[_FindingTemplate] = []
    weights = {
        Severity.CRITICAL: 1,
        Severity.MAJOR: 3,
        Severity.MINOR: 4,
        Severity.INFO: 2,
    }
    for template in _FINDING_TEMPLATES:
        weighted_templates.extend([template] * weights[template.severity])

    records: list[ReviewRecord] = []
    pr_counters = {repo.name: 100 for repo in _REPOS}

    for idx in range(count):
        repo_tpl = _REPOS[idx % len(_REPOS)]
        # Reuse PR numbers occasionally (~15%) to mimic follow-up synchronize pushes.
        if idx > 5 and rng.random() < 0.15:
            pr_number = pr_counters[repo_tpl.name]
        else:
            pr_counters[repo_tpl.name] += rng.randint(1, 3)
            pr_number = pr_counters[repo_tpl.name]

        days_ago = rng.randint(0, days_span - 1)
        hours_offset = rng.randint(0, 23)
        minutes_offset = rng.randint(0, 59)
        created_at = reference_now - timedelta(
            days=days_ago,
            hours=hours_offset,
            minutes=minutes_offset,
        )

        is_failed = idx % 17 == 16
        files_reviewed = 0 if is_failed else rng.randint(1, 9)
        files_skipped = rng.randint(0, 3)
        duration_seconds = round(rng.uniform(0.65, 7.80), 3)

        findings: list[Finding] = []
        if not is_failed:
            # ~15% clean PRs, otherwise 1-6 findings across repo files.
            finding_count = 0 if rng.random() < 0.15 else rng.randint(1, 6)
            for _ in range(finding_count):
                tpl = rng.choice(weighted_templates)
                findings.append(
                    Finding(
                        file=rng.choice(repo_tpl.files),
                        line=rng.randint(8, 220),
                        severity=tpl.severity,
                        category=tpl.category,
                        title=tpl.title,
                        message=tpl.message,
                        suggestion=tpl.suggestion,
                    )
                )

        head_sha = f"{rng.getrandbits(160):040x}"
        title = repo_tpl.pr_titles[(idx // len(_REPOS)) % len(repo_tpl.pr_titles)]

        records.append(
            ReviewRecord(
                delivery_id=f"demo-seed-{idx + 1:03d}",
                repo_full_name=repo_tpl.name,
                pr_number=pr_number,
                head_sha=head_sha,
                title=title,
                author=rng.choice(_AUTHORS),
                status="failed" if is_failed else "success",
                error_message=rng.choice(_FAILURE_ERRORS) if is_failed else None,
                findings=tuple(findings),
                model_used=rng.choice(_MODELS),
                duration_seconds=duration_seconds,
                reviewed_files_count=files_reviewed,
                skipped_files_count=files_skipped,
                inline_comments_count=len(findings),
                created_at=created_at,
            )
        )

    return records


def seed_demo_data(
    database_url: str | None = None,
    *,
    count: int = DEFAULT_REVIEW_COUNT,
    days_span: int = DEFAULT_DAYS_SPAN,
    now: datetime | None = None,
) -> tuple[int, int]:
    """Seed the database with demo reviews, returning (total_after, newly_added)."""
    resolved_url = database_url or resolve_database_url()
    storage = SQLiteReviewStorage(resolved_url)
    try:
        before = len(storage.list_reviews())
        for record in build_demo_records(
            count=count,
            days_span=days_span,
            now=now,
        ):
            storage.save_review(record)
        after = len(storage.list_reviews())
        return after, after - before
    finally:
        storage.close()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for scripts/seed_demo.py."""
    parser = argparse.ArgumentParser(
        description="Seed AutoReview SQLite database with demo PR review records.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Optional SQLAlchemy database URL (defaults to DATABASE_URL or .env).",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=DEFAULT_REVIEW_COUNT,
        help="Number of demo reviews to seed (default: 60).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS_SPAN,
        help="Spread reviews across the past N days (default: 45).",
    )
    args = parser.parse_args(argv)

    resolved_url = args.database_url or resolve_database_url()
    total, added = seed_demo_data(
        resolved_url,
        count=args.count,
        days_span=args.days,
    )
    print(
        f"Seeded {added} new demo review(s) into {resolved_url} "
        f"(total reviews in DB: {total})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
