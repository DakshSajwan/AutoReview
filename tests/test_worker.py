"""Tests for ReviewJob, ReviewWorker, and end-to-end review pipeline."""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

import httpx
import pytest

from autoreview.config import AppConfig, load_config
from autoreview.github_client import GitHubClient
from autoreview.llm.base import LLMClient, LLMError
from autoreview.llm.fake import FakeLLM
from autoreview.models import Category, Finding, ReviewResult, Severity
from autoreview.storage import InMemoryReviewStorage
from autoreview.worker import ReviewJob, ReviewWorker, process_review_job


def _make_job(
    delivery_id: str = "deliv-1",
    *,
    head_sha: str = "abc123def456",
    pr_number: int = 42,
) -> ReviewJob:
    return ReviewJob(
        delivery_id=delivery_id,
        repo_full_name="octo-org/hello-world",
        pr_number=pr_number,
        head_sha=head_sha,
        github_token="ghp_super_secret_token",
        title="Fix edge case",
        author="octocat",
        installation_id=99,
    )


def _fake_config(**overrides: str) -> AppConfig:
    env: dict[str, str] = {
        "LLM_PROVIDER": "fake",
        "MIN_SEVERITY_TO_POST": "minor",
    }
    env.update(overrides)
    return load_config(env, testing=True)


def _mock_github_factory(
    pr_files_payload: list[dict[str, Any]],
    *,
    post_responses: list[httpx.Response] | None = None,
    get_files_response: httpx.Response | None = None,
) -> tuple[Any, list[dict[str, Any]], list[httpx.Request]]:
    posted_reviews: list[dict[str, Any]] = []
    requests_seen: list[httpx.Request] = []
    queued_post_responses = list(post_responses or [])

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        if request.method == "GET" and request.url.path.endswith("/files"):
            if get_files_response is not None:
                return get_files_response
            return httpx.Response(200, json=pr_files_payload)
        if request.method == "POST" and request.url.path.endswith("/reviews"):
            posted_reviews.append(json.loads(request.content.decode("utf-8")))
            if queued_post_responses:
                return queued_post_responses.pop(0)
            return httpx.Response(200, json={"id": 1001})
        return httpx.Response(404, json={"message": "Not Found"})

    transport = httpx.MockTransport(handler)

    def factory(token: str) -> GitHubClient:
        return GitHubClient(
            token,
            max_retries=0,
            sleep_fn=lambda _d: None,
            transport=transport,
        )

    return factory, posted_reviews, requests_seen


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


def test_pipeline_happy_path_with_fake_llm_and_mocked_github() -> None:
    pr_files = [
        {
            "filename": "package-lock.json",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n {}\n+{}",
            "additions": 1,
            "deletions": 0,
        },
        {
            "filename": "app/runner.py",
            "status": "modified",
            "patch": (
                "@@ -10,1 +10,3 @@\n"
                " def run(expr: str):\n"
                "+    # TODO: tighten input validation\n"
                "+    return eval(expr)"
            ),
            "additions": 2,
            "deletions": 0,
        },
    ]
    gh_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()
    job = _make_job("deliv-happy", head_sha="head-sha-1")

    process_review_job(
        job,
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )

    assert len(posted_reviews) == 1
    posted = posted_reviews[0]
    assert posted["commit_id"] == "head-sha-1"
    assert posted["event"] == "COMMENT"
    assert len(posted["comments"]) == 2

    # Critical comes before minor.
    first_comment, second_comment = posted["comments"]
    assert first_comment["path"] == "app/runner.py"
    assert first_comment["line"] == 12
    assert first_comment["side"] == "RIGHT"
    assert "🔴" in first_comment["body"]
    assert "`security`" in first_comment["body"]
    assert "<details>" in first_comment["body"]

    assert second_comment["line"] == 11
    assert "🟡" in second_comment["body"]
    assert "`maintainability`" in second_comment["body"]

    body = posted["body"]
    assert "🔴 Critical: 1" in body
    assert "🟡 Minor: 1" in body
    assert "### Skipped files" in body
    assert "`package-lock.json`: lockfile" in body
    assert "`fake`" in body

    records = storage.list_reviews()
    assert len(records) == 1
    assert records[0].status == "success"
    assert len(records[0].findings) == 2
    assert records[0].inline_comments_count == 2
    assert records[0].skipped_files_count == 1


def test_pipeline_filters_invalid_diff_lines() -> None:
    pr_files = [
        {
            "filename": "app/service.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n x = 1\n+y = eval(x)",
            "additions": 1,
            "deletions": 0,
        }
    ]
    gh_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()
    canned = ReviewResult(
        summary="Checked app/service.py.",
        findings=[
            Finding(
                file="app/service.py",
                line=2,
                severity=Severity.CRITICAL,
                category=Category.SECURITY,
                title="Valid line finding",
                message="Avoid eval.",
            ),
            Finding(
                file="app/service.py",
                line=500,
                severity=Severity.CRITICAL,
                category=Category.BUG,
                title="Invalid line finding",
                message="Line 500 does not exist in diff.",
            ),
        ],
    )

    process_review_job(
        _make_job("deliv-invalid-line"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(canned_result=canned),
    )

    assert len(posted_reviews) == 1
    assert len(posted_reviews[0]["comments"]) == 1
    assert posted_reviews[0]["comments"][0]["line"] == 2
    assert "Invalid line finding" not in posted_reviews[0]["body"]
    records = storage.list_reviews()
    assert records[0].status == "success"
    assert len(records[0].findings) == 1


def test_pipeline_handles_overflow_comments() -> None:
    patch_lines = ["@@ -1,1 +1,36 @@", " start = 0"]
    for idx in range(2, 37):
        patch_lines.append(f"+item_{idx} = {idx}  # TODO: fix {idx}")
    pr_files = [
        {
            "filename": "app/bulk.py",
            "status": "modified",
            "patch": "\n".join(patch_lines),
            "additions": 35,
            "deletions": 0,
        }
    ]
    gh_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-overflow"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )

    assert len(posted_reviews) == 1
    assert len(posted_reviews[0]["comments"]) == 30
    assert "inline comment limit of 30 reached" in posted_reviews[0]["body"]
    records = storage.list_reviews()
    assert records[0].status == "success"
    assert len(records[0].findings) == 35
    assert records[0].inline_comments_count == 30


def test_pipeline_isolates_single_file_failure() -> None:
    pr_files = [
        {
            "filename": "app/good.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n x = 1\n+# TODO: document x",
            "additions": 1,
            "deletions": 0,
        },
        {
            "filename": "app/bad.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n a = 1\n+b = 2",
            "additions": 1,
            "deletions": 0,
        },
    ]

    class _PartialFailLLM(LLMClient):
        def __init__(self) -> None:
            self._delegate = FakeLLM()

        def review_file(
            self,
            file_path: str,
            annotated_patch: str,
            language_hint: str | None = None,
        ) -> ReviewResult:
            if file_path == "app/bad.py":
                raise LLMError("Simulated 503 for bad.py")
            self.last_validation_error = None
            self.last_model_used = "fake"
            return self._delegate.review_file(file_path, annotated_patch, language_hint)

    gh_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-one-fail"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: _PartialFailLLM(),
    )

    assert len(posted_reviews) == 1
    assert len(posted_reviews[0]["comments"]) == 1
    assert posted_reviews[0]["comments"][0]["path"] == "app/good.py"
    assert "### Not reviewed" in posted_reviews[0]["body"]
    assert "`app/bad.py`: not reviewed" in posted_reviews[0]["body"]

    records = storage.list_reviews()
    assert len(records) == 1
    assert records[0].status == "success"
    assert records[0].reviewed_files_count == 1
    assert records[0].failed_files_count == 1


def test_pipeline_posts_short_no_issues_found_when_zero_findings() -> None:
    pr_files = [
        {
            "filename": "app/clean.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n x = 1\n+y = x + 1",
            "additions": 1,
            "deletions": 0,
        }
    ]
    gh_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-zero"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )

    assert len(posted_reviews) == 1
    assert posted_reviews[0]["comments"] == []
    assert "No issues found" in posted_reviews[0]["body"]
    assert "`fake`" in posted_reviews[0]["body"]
    records = storage.list_reviews()
    assert records[0].status == "success"
    assert records[0].findings == ()


def test_pipeline_skips_duplicate_head_sha_after_success() -> None:
    pr_files = [
        {
            "filename": "app/clean.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n x = 1\n+y = 2",
            "additions": 1,
            "deletions": 0,
        }
    ]
    gh_factory, posted_reviews, requests_seen = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-first", head_sha="same-sha"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )
    requests_after_first = len(requests_seen)

    process_review_job(
        _make_job("deliv-second", head_sha="same-sha"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )

    assert len(posted_reviews) == 1
    assert len(requests_seen) == requests_after_first
    assert len(storage.list_reviews()) == 1


def test_pipeline_github_422_fallback_retries_and_succeeds() -> None:
    pr_files = [
        {
            "filename": "app/risky.py",
            "status": "modified",
            "patch": ("@@ -1,1 +1,3 @@\n a = 1\n+# TODO: revisit\n+b = eval('1')"),
            "additions": 2,
            "deletions": 0,
        }
    ]
    resp_422 = httpx.Response(
        422,
        json={
            "message": "Validation Failed",
            "errors": [
                {
                    "index": 1,
                    "field": "comments[1].line",
                    "message": "Line could not be resolved",
                }
            ],
        },
    )
    resp_200 = httpx.Response(200, json={"id": 2002})
    gh_factory, posted_reviews, _ = _mock_github_factory(
        pr_files,
        post_responses=[resp_422, resp_200],
    )
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-422"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )

    assert len(posted_reviews) == 2
    # First attempt had 2 inline comments; fallback moved index 1 into body.
    assert len(posted_reviews[0]["comments"]) == 2
    assert len(posted_reviews[1]["comments"]) == 1
    assert (
        "Additional review comments (could not be attached inline)"
        in (posted_reviews[1]["body"])
    )
    assert storage.list_reviews()[0].status == "success"


def test_pipeline_logs_delivery_id_and_persists_failure_without_escaping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    gh_factory, _, _ = _mock_github_factory(
        [],
        get_files_response=httpx.Response(502, json={"message": "Bad Gateway"}),
    )
    storage = InMemoryReviewStorage()
    job = _make_job("deliv-fail-502")

    with caplog.at_level(logging.ERROR):
        process_review_job(
            job,
            config=_fake_config(),
            storage=storage,
            github_client_factory=gh_factory,
            llm_factory=lambda _cfg: FakeLLM(),
        )

    assert "deliv-fail-502" in caplog.text
    assert "ghp_super_secret_token" not in caplog.text

    records = storage.list_reviews()
    assert len(records) == 1
    assert records[0].status == "failed"
    assert records[0].error_message is not None
    assert "502" in records[0].error_message
    assert not storage.has_successful_review(
        job.repo_full_name,
        job.pr_number,
        job.head_sha,
    )


def test_pipeline_retries_head_sha_after_previous_failure() -> None:
    pr_files = [
        {
            "filename": "app/clean.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n x = 1\n+y = 2",
            "additions": 1,
            "deletions": 0,
        }
    ]
    fail_factory, _, _ = _mock_github_factory(
        pr_files,
        get_files_response=httpx.Response(503, json={"message": "Unavailable"}),
    )
    ok_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-attempt-1", head_sha="retry-sha"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=fail_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )
    assert storage.list_reviews()[0].status == "failed"

    process_review_job(
        _make_job("deliv-attempt-2", head_sha="retry-sha"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=ok_factory,
        llm_factory=lambda _cfg: FakeLLM(),
    )
    assert len(posted_reviews) == 1
    assert storage.list_reviews()[0].status == "success"


def test_pipeline_all_files_failing_records_failed_without_posting() -> None:
    pr_files = [
        {
            "filename": "app/broken.py",
            "status": "modified",
            "patch": "@@ -1,1 +1,2 @@\n x = 1\n+y = 2",
            "additions": 1,
            "deletions": 0,
        }
    ]

    class _AlwaysFailLLM(LLMClient):
        def review_file(
            self,
            file_path: str,
            annotated_patch: str,
            language_hint: str | None = None,
        ) -> ReviewResult:
            raise LLMError("upstream down")

    gh_factory, posted_reviews, _ = _mock_github_factory(pr_files)
    storage = InMemoryReviewStorage()

    process_review_job(
        _make_job("deliv-all-fail", head_sha="all-fail-sha"),
        config=_fake_config(),
        storage=storage,
        github_client_factory=gh_factory,
        llm_factory=lambda _cfg: _AlwaysFailLLM(),
    )

    assert posted_reviews == []
    records = storage.list_reviews()
    assert len(records) == 1
    assert records[0].status == "failed"
    assert "upstream down" in (records[0].error_message or "")
    assert not storage.has_successful_review(
        "octo-org/hello-world",
        42,
        "all-fail-sha",
    )
