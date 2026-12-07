"""Tests for SQLiteReviewStorage, schema/WAL setup, and aggregation queries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import inspect, text

from autoreview.models import Category, Finding, Severity
from autoreview.storage import InMemoryReviewStorage, ReviewRecord, SQLiteReviewStorage


def _make_finding(
    *,
    file: str = "app.py",
    line: int = 10,
    severity: Severity = Severity.MAJOR,
    category: Category = Category.BUG,
    title: str = "Sample finding",
) -> Finding:
    return Finding(
        file=file,
        line=line,
        severity=severity,
        category=category,
        title=title,
        message="Detailed explanation.",
        suggestion="Apply fix.",
    )


def _make_record(
    *,
    delivery_id: str = "deliv-1",
    repo: str = "acme/repo",
    pr_number: int = 1,
    head_sha: str = "sha-1",
    status: str = "success",
    error_message: str | None = None,
    findings: tuple[Finding, ...] | None = None,
    duration_seconds: float = 1.25,
    created_at: datetime | None = None,
) -> ReviewRecord:
    resolved_findings = (_make_finding(),) if findings is None else findings
    return ReviewRecord(
        delivery_id=delivery_id,
        repo_full_name=repo,
        pr_number=pr_number,
        head_sha=head_sha,
        title=f"PR #{pr_number}",
        author="octocat",
        status=status,  # type: ignore[arg-type]
        error_message=error_message,
        findings=resolved_findings,
        model_used="gemini-4-hydrogen",
        duration_seconds=duration_seconds,
        reviewed_files_count=2,
        skipped_files_count=1,
        created_at=created_at or datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
    )


def test_in_memory_storage_idempotency_and_ordering() -> None:
    storage = InMemoryReviewStorage()
    assert not storage.has_successful_review("acme/repo", 1, "sha-1")

    storage.save_review(
        _make_record(delivery_id="d1", status="failed", error_message="503")
    )
    assert not storage.has_successful_review("acme/repo", 1, "sha-1")

    storage.save_review(_make_record(delivery_id="d2", status="success"))
    assert storage.has_successful_review("acme/repo", 1, "sha-1")
    assert not storage.has_successful_review("acme/repo", 1, "sha-2")

    storage.save_review(_make_record(delivery_id="d3", head_sha="sha-2"))
    assert [r.delivery_id for r in storage.list_reviews()] == ["d3", "d2", "d1"]


def test_sqlite_storage_creates_directory_tables_indexes_and_wal(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "nested" / "data" / "autoreview.db"
    storage = SQLiteReviewStorage(f"sqlite:///{db_path}")
    try:
        assert db_path.parent.is_dir()
        assert db_path.is_file()

        with storage.engine.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
            assert str(journal_mode).lower() == "wal"

        inspector = inspect(storage.engine)
        tables = set(inspector.get_table_names())
        assert {"reviews", "findings"} <= tables

        review_cols = {col["name"] for col in inspector.get_columns("reviews")}
        assert {
            "id",
            "delivery_id",
            "repo",
            "pr_number",
            "pr_title",
            "pr_author",
            "head_sha",
            "status",
            "model",
            "files_reviewed",
            "files_skipped",
            "duration_ms",
            "error",
            "created_at",
        } <= review_cols

        finding_cols = {col["name"] for col in inspector.get_columns("findings")}
        assert {
            "id",
            "review_id",
            "file",
            "line",
            "severity",
            "category",
            "title",
            "message",
            "suggestion",
        } <= finding_cols

        review_indexed_cols = {
            col
            for idx in inspector.get_indexes("reviews")
            for col in idx["column_names"]
        }
        assert {"created_at", "repo"} <= review_indexed_cols

        finding_indexed_cols = {
            col
            for idx in inspector.get_indexes("findings")
            for col in idx["column_names"]
        }
        assert "severity" in finding_indexed_cols
    finally:
        storage.close()


def test_sqlite_storage_persists_idempotency_and_review_detail(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'data' / 'test.db'}"
    storage = SQLiteReviewStorage(db_url)
    try:
        storage.save_review(
            _make_record(
                delivery_id="d-fail",
                status="failed",
                error_message="boom",
                findings=(),
            )
        )
        assert not storage.has_successful_review("acme/repo", 1, "sha-1")

        storage.save_review(
            _make_record(
                delivery_id="d-ok",
                findings=(
                    _make_finding(
                        file="b.py",
                        line=5,
                        severity=Severity.MINOR,
                        category=Category.STYLE,
                        title="Minor style",
                    ),
                    _make_finding(
                        file="a.py",
                        line=20,
                        severity=Severity.INFO,
                        category=Category.DOCUMENTATION,
                        title="Doc note",
                    ),
                    _make_finding(
                        file="a.py",
                        line=12,
                        severity=Severity.CRITICAL,
                        category=Category.SECURITY,
                        title="SQL injection",
                    ),
                ),
            )
        )
    finally:
        storage.close()

    # Re-open against the same SQLite file to verify persistence across restarts.
    reopened = SQLiteReviewStorage(db_url)
    try:
        assert reopened.has_successful_review("acme/repo", 1, "sha-1")
        reviews = reopened.list_reviews()
        assert len(reviews) == 2
        ok_id = next(r.id for r in reviews if r.delivery_id == "d-ok")
        assert ok_id is not None

        detail = reopened.get_review_detail(ok_id)
        assert detail is not None
        assert detail.pr_url == "https://github.com/acme/repo/pull/1"
        assert [(f.file, f.severity, f.line) for f in detail.findings] == [
            ("a.py", "critical", 12),
            ("a.py", "info", 20),
            ("b.py", "minor", 5),
        ]
    finally:
        reopened.close()


def test_sqlite_aggregation_queries_and_filters() -> None:
    storage = SQLiteReviewStorage("sqlite:///:memory:")
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    try:
        empty_stats = storage.get_dashboard_stats(days=7, now=now)
        assert empty_stats.kpis.total_reviews == 0
        assert empty_stats.kpis.prs_reviewed == 0
        assert empty_stats.kpis.total_findings == 0
        assert empty_stats.kpis.avg_findings_per_pr == 0.0
        assert empty_stats.kpis.avg_review_time_ms == 0.0
        assert len(empty_stats.findings_per_day.labels) == 7

        # Today: acme/api PR #10 (success, 2 findings, 1.0s)
        storage.save_review(
            _make_record(
                delivery_id="d1",
                repo="acme/api",
                pr_number=10,
                head_sha="s1",
                duration_seconds=1.0,
                created_at=now - timedelta(hours=2),
                findings=(
                    _make_finding(
                        severity=Severity.CRITICAL,
                        category=Category.SECURITY,
                        title="Secret exposed",
                    ),
                    _make_finding(
                        severity=Severity.MINOR,
                        category=Category.MAINTAINABILITY,
                        title="TODO marker",
                    ),
                ),
            )
        )
        # 2 days ago: acme/api PR #10 second push (success, 1 finding, 2.0s)
        storage.save_review(
            _make_record(
                delivery_id="d2",
                repo="acme/api",
                pr_number=10,
                head_sha="s2",
                duration_seconds=2.0,
                created_at=now - timedelta(days=2),
                findings=(
                    _make_finding(
                        severity=Severity.MAJOR,
                        category=Category.BUG,
                        title="Null deref",
                    ),
                ),
            )
        )
        # 3 days ago: acme/web PR #5 (success, 1 finding, 3.0s)
        storage.save_review(
            _make_record(
                delivery_id="d3",
                repo="acme/web",
                pr_number=5,
                head_sha="w1",
                duration_seconds=3.0,
                created_at=now - timedelta(days=3),
                findings=(
                    _make_finding(
                        severity=Severity.INFO,
                        category=Category.STYLE,
                        title="Formatting nit",
                    ),
                ),
            )
        )
        # 4 days ago: acme/web PR #6 failed (0 findings, 2.0s)
        storage.save_review(
            _make_record(
                delivery_id="d4",
                repo="acme/web",
                pr_number=6,
                head_sha="w2",
                status="failed",
                error_message="GitHub 503",
                duration_seconds=2.0,
                created_at=now - timedelta(days=4),
                findings=(),
            )
        )
        # 45 days ago: old review outside 7-day and 30-day windows, inside 90-day window
        storage.save_review(
            _make_record(
                delivery_id="d5",
                repo="acme/legacy",
                pr_number=1,
                head_sha="old1",
                duration_seconds=4.0,
                created_at=now - timedelta(days=45),
                findings=(
                    _make_finding(
                        severity=Severity.MAJOR,
                        category=Category.BUG,
                        title="Old bug",
                    ),
                ),
            )
        )

        stats_30 = storage.get_dashboard_stats(days=30, now=now)
        assert stats_30.available_repos == ("acme/api", "acme/legacy", "acme/web")
        assert stats_30.kpis.total_reviews == 4
        # Distinct successful PRs: (acme/api, 10) and (acme/web, 5)
        assert stats_30.kpis.prs_reviewed == 2
        assert stats_30.kpis.total_findings == 4
        assert stats_30.kpis.avg_findings_per_pr == 2.0
        assert stats_30.kpis.avg_review_time_ms == 2000.0

        assert stats_30.top_repos[0].repo == "acme/api"
        assert stats_30.top_repos[0].finding_count == 3
        assert stats_30.top_repos[0].review_count == 2
        assert stats_30.top_repos[1].repo == "acme/web"
        assert stats_30.top_repos[1].finding_count == 1

        # Daily stacked series checks
        assert len(stats_30.findings_per_day.labels) == 30
        today_idx = stats_30.findings_per_day.labels.index(now.date().isoformat())
        assert stats_30.findings_per_day.critical[today_idx] == 1
        assert stats_30.findings_per_day.minor[today_idx] == 1

        # Category breakdown checks
        assert set(stats_30.findings_by_category.labels) == {
            "security",
            "maintainability",
            "bug",
            "style",
        }

        # Repo filter isolates acme/api while keeping available_repos complete
        api_stats = storage.get_dashboard_stats(repo="acme/api", days=7, now=now)
        assert api_stats.repo_filter == "acme/api"
        assert api_stats.kpis.total_reviews == 2
        assert api_stats.kpis.prs_reviewed == 1
        assert api_stats.kpis.total_findings == 3
        assert api_stats.kpis.avg_findings_per_pr == 3.0
        assert api_stats.available_repos == ("acme/api", "acme/legacy", "acme/web")

        # 90-day window includes the 45-day-old acme/legacy review
        stats_90 = storage.get_dashboard_stats(days=90, now=now)
        assert stats_90.kpis.total_reviews == 5
        assert stats_90.kpis.total_findings == 5
    finally:
        storage.close()


def test_in_memory_storage_queries_and_dashboard_stats() -> None:
    storage = InMemoryReviewStorage()
    assert storage.get_demo_data_mode() == "none"
    assert storage.get_review_detail(999) is None

    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    storage.save_review(
        _make_record(
            delivery_id="demo-seed-101",
            repo="acme/alpha",
            pr_number=1,
            head_sha="sha1",
            created_at=now,
            findings=(
                _make_finding(
                    file="a.py",
                    line=20,
                    severity=Severity.MINOR,
                    category=Category.STYLE,
                    title="Minor style",
                ),
                _make_finding(
                    file="a.py",
                    line=10,
                    severity=Severity.CRITICAL,
                    category=Category.SECURITY,
                    title="Critical sec",
                ),
            ),
        )
    )
    assert storage.get_demo_data_mode() == "all"

    storage.save_review(
        _make_record(
            delivery_id="live-202",
            repo="acme/beta",
            pr_number=2,
            head_sha="sha2",
            created_at=now - timedelta(days=2),
            findings=(),
        )
    )
    assert storage.get_demo_data_mode() == "mixed"
    assert storage.list_repos() == ["acme/alpha", "acme/beta"]

    reviews = storage.list_reviews()
    assert len(reviews) == 2
    detail = storage.get_review_detail(reviews[1].id or 0)
    assert detail is not None
    assert [f.severity for f in detail.findings] == ["critical", "minor"]

    stats = storage.get_dashboard_stats(repo="acme/alpha", days=7, now=now)
    assert stats.kpis.total_reviews == 1
    assert stats.kpis.total_findings == 2
    assert stats.available_repos == ("acme/alpha", "acme/beta")
    assert stats.top_repos[0].repo == "acme/alpha"
