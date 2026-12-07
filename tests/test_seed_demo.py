"""Tests for scripts/seed_demo.py demo database seeder."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from autoreview.storage import SQLiteReviewStorage
from scripts.seed_demo import main, resolve_database_url, seed_demo_data


def test_seed_demo_data_populates_60_reviews_across_3_repos_and_45_days(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'data' / 'demo.db'}"
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    total, added = seed_demo_data(db_url, now=now)
    assert total == 60
    assert added == 60

    # Re-running seed is idempotent due to unique delivery_id.
    total_again, added_again = seed_demo_data(db_url, now=now)
    assert total_again == 60
    assert added_again == 0

    storage = SQLiteReviewStorage(db_url)
    try:
        repos = storage.list_repos()
        assert len(repos) == 3

        reviews = storage.list_reviews()
        assert len(reviews) == 60
        assert {r.status for r in reviews} == {"success", "failed"}
        assert all(r.model_used == "demo-model" for r in reviews)

        durations = {r.duration_seconds for r in reviews}
        assert len(durations) > 20

        severities = {f.severity.value for r in reviews for f in r.findings}
        assert severities == {"critical", "major", "minor", "info"}

        categories = {f.category.value for r in reviews for f in r.findings}
        assert len(categories) >= 6

        stats_7 = storage.get_dashboard_stats(days=7, now=now)
        stats_30 = storage.get_dashboard_stats(days=30, now=now)
        stats_90 = storage.get_dashboard_stats(days=90, now=now)

        assert 0 < stats_7.kpis.total_reviews < stats_30.kpis.total_reviews
        assert stats_30.kpis.total_reviews < stats_90.kpis.total_reviews == 60
    finally:
        storage.close()


def test_resolve_database_url_prefers_env_then_dotenv(
    tmp_path: Path,
    monkeypatch,
) -> None:
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("DATABASE_URL=sqlite:///custom/from_dotenv.db\n")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert resolve_database_url(dotenv_file) == "sqlite:///custom/from_dotenv.db"

    monkeypatch.setenv("DATABASE_URL", "sqlite:///custom/from_env.db")
    assert resolve_database_url(dotenv_file) == "sqlite:///custom/from_env.db"


def test_seed_demo_cli_main_succeeds(
    tmp_path: Path,
    capsys,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'cli_demo.db'}"
    exit_code = main(["--database-url", db_url, "--count", "12", "--days", "15"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Seeded 12 new demo review(s)" in captured.out
