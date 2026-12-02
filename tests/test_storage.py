"""Tests for the InMemoryReviewStorage persistence stub."""

from __future__ import annotations

from autoreview.models import Category, Finding, Severity
from autoreview.storage import InMemoryReviewStorage, ReviewRecord


def _make_record(
    *,
    delivery_id: str = "deliv-1",
    repo: str = "acme/repo",
    pr_number: int = 1,
    head_sha: str = "sha-1",
    status: str = "success",
    error_message: str | None = None,
) -> ReviewRecord:
    return ReviewRecord(
        delivery_id=delivery_id,
        repo_full_name=repo,
        pr_number=pr_number,
        head_sha=head_sha,
        title="Sample PR",
        author="octocat",
        status=status,  # type: ignore[arg-type]
        error_message=error_message,
        findings=(
            Finding(
                file="app.py",
                line=2,
                severity=Severity.MAJOR,
                category=Category.BUG,
                title="Sample finding",
                message="Sample message.",
            ),
        ),
    )


def test_storage_tracks_successful_reviews_for_idempotency() -> None:
    storage = InMemoryReviewStorage()
    assert not storage.has_successful_review("acme/repo", 1, "sha-1")

    storage.save_review(
        _make_record(delivery_id="d1", status="failed", error_message="503")
    )
    assert not storage.has_successful_review("acme/repo", 1, "sha-1")

    storage.save_review(_make_record(delivery_id="d2", status="success"))
    assert storage.has_successful_review("acme/repo", 1, "sha-1")
    assert not storage.has_successful_review("acme/repo", 1, "sha-2")
    assert not storage.has_successful_review("acme/other", 1, "sha-1")


def test_storage_list_reviews_returns_newest_first() -> None:
    storage = InMemoryReviewStorage()
    first = _make_record(delivery_id="d1")
    second = _make_record(delivery_id="d2", head_sha="sha-2")

    storage.save_review(first)
    storage.save_review(second)

    listed = storage.list_reviews()
    assert [record.delivery_id for record in listed] == ["d2", "d1"]
