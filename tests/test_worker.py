"""Tests for ReviewJob and bounded ReviewWorker execution."""

from __future__ import annotations

import logging
import threading

import pytest

from autoreview.worker import ReviewJob, ReviewWorker, process_review_job


def _make_job(delivery_id: str = "deliv-1") -> ReviewJob:
    return ReviewJob(
        delivery_id=delivery_id,
        repo_full_name="octo-org/hello-world",
        pr_number=42,
        head_sha="abc123def456",
        github_token="ghp_super_secret_token",
        title="Fix edge case",
        author="octocat",
        installation_id=99,
    )


def test_review_job_excludes_token_from_repr() -> None:
    job = _make_job()
    assert "ghp_super_secret_token" not in repr(job)
    assert job.github_token == "ghp_super_secret_token"


def test_review_worker_executes_submitted_job() -> None:
    seen: list[ReviewJob] = []
    done = threading.Event()

    def handler(job: ReviewJob) -> None:
        seen.append(job)
        done.set()

    worker = ReviewWorker(max_workers=2, handler=handler)
    try:
        job = _make_job()
        future = worker.submit(job)
        future.result(timeout=2)
        assert done.is_set()
        assert seen == [job]
    finally:
        worker.shutdown(wait=True)


def test_review_worker_rejects_non_positive_workers() -> None:
    with pytest.raises(ValueError, match="max_workers"):
        ReviewWorker(max_workers=0)


def test_review_worker_logs_handler_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def failing_handler(_job: ReviewJob) -> None:
        raise RuntimeError("boom")

    worker = ReviewWorker(max_workers=2, handler=failing_handler)
    try:
        with caplog.at_level(logging.ERROR):
            future = worker.submit(_make_job("deliv-err"))
            future.result(timeout=2)
        assert "Review job failed" in caplog.text
        assert "deliv-err" in caplog.text
    finally:
        worker.shutdown(wait=True)


def test_process_review_job_stub_logs_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    job = _make_job("deliv-log")
    with caplog.at_level(logging.INFO):
        process_review_job(job)

    assert "deliv-log" in caplog.text
    assert "octo-org/hello-world" in caplog.text
    assert "ghp_super_secret_token" not in caplog.text
