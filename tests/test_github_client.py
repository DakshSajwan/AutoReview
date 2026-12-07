"""Tests for GitHubClient pagination, retries, rate limits, and 422 fallback."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from autoreview.github_client import (
    GitHubAPIError,
    GitHubClient,
    PRFile,
    ReviewComment,
    _append_fallback_comments,
    _extract_invalid_comment_indices,
    _is_rate_limit_response,
    _parse_retry_after,
)


def test_client_sends_required_headers_and_timeout() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=[])

    with GitHubClient(
        "ghp_secret_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        assert client._client.timeout.read == 20.0
        assert str(client._client.base_url) == "https://api.github.com"
        client.get_pr_files("acme/repo", 1)

    assert len(captured) == 1
    headers = captured[0].headers
    assert headers["authorization"] == "Bearer ghp_secret_token"
    assert headers["accept"] == "application/vnd.github+json"
    assert headers["x-github-api-version"] == "2022-11-28"
    assert "AutoReview" in headers["user-agent"]


def test_get_pr_files_paginates_and_handles_missing_patch() -> None:
    requests_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        page = request.url.params.get("page", "1")
        assert request.url.params.get("per_page") == "100"

        if page == "1":
            return httpx.Response(
                200,
                headers={
                    "Link": (
                        "<https://api.github.com/repos/acme/repo/pulls/12/files"
                        '?per_page=100&page=2>; rel="next"'
                    )
                },
                json=[
                    {
                        "filename": "src/app.py",
                        "status": "modified",
                        "patch": "@@ -1 +1 @@\n-a\n+b",
                        "additions": 1,
                        "deletions": 1,
                    }
                ],
            )
        return httpx.Response(
            200,
            json=[
                {
                    "filename": "assets/logo.png",
                    "status": "added",
                    "additions": 0,
                    "deletions": 0,
                }
            ],
        )

    with GitHubClient(
        "ghp_token",
        transport=httpx.MockTransport(handler),
    ) as client:
        files = client.get_pr_files("acme/repo", 12)

    assert len(requests_seen) == 2
    assert files == [
        PRFile(
            filename="src/app.py",
            status="modified",
            patch="@@ -1 +1 @@\n-a\n+b",
            additions=1,
            deletions=1,
        ),
        PRFile(
            filename="assets/logo.png",
            status="added",
            patch=None,
            additions=0,
            deletions=0,
        ),
    ]


def test_post_review_sends_comment_event_and_right_side() -> None:
    sent_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/repos/acme/repo/pulls/7/reviews"
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": 9001})

    comments = [ReviewComment(path="src/app.py", line=15, body="Check None here.")]
    with GitHubClient("ghp_token", transport=httpx.MockTransport(handler)) as client:
        result = client.post_review(
            "acme/repo",
            7,
            "deadbeef",
            "Summary body",
            comments,
        )

    assert result == {"id": 9001}
    assert sent_payloads == [
        {
            "commit_id": "deadbeef",
            "body": "Summary body",
            "event": "COMMENT",
            "comments": [
                {
                    "path": "src/app.py",
                    "line": 15,
                    "side": "RIGHT",
                    "body": "Check None here.",
                }
            ],
        }
    ]


def test_post_review_retries_once_on_422_with_indexed_invalid_comment() -> None:
    sent_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        sent_payloads.append(payload)
        if len(sent_payloads) == 1:
            return httpx.Response(
                422,
                json={
                    "message": "Unprocessable Entity",
                    "errors": [
                        {
                            "resource": "PullRequestReviewComment",
                            "field": "line",
                            "code": "invalid",
                            "index": 1,
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"id": 42})

    comments = [
        ReviewComment(path="src/a.py", line=10, body="Valid inline finding"),
        ReviewComment(path="src/b.py", line=999, body="Out-of-diff finding"),
    ]
    with GitHubClient("ghp_token", transport=httpx.MockTransport(handler)) as client:
        result = client.post_review(
            "acme/repo", 5, "sha123", "Overall review", comments
        )

    assert result == {"id": 42}
    assert len(sent_payloads) == 2
    retry_payload = sent_payloads[1]
    assert retry_payload["comments"] == [
        {
            "path": "src/a.py",
            "line": 10,
            "side": "RIGHT",
            "body": "Valid inline finding",
        }
    ]
    assert "Overall review" in retry_payload["body"]
    assert "`src/b.py:999`: Out-of-diff finding" in retry_payload["body"]


def test_post_review_retries_once_on_generic_422_without_losing_findings() -> None:
    sent_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        sent_payloads.append(payload)
        if len(sent_payloads) == 1:
            return httpx.Response(
                422,
                json={
                    "message": "Unprocessable Entity",
                    "errors": ["Line could not be resolved"],
                },
            )
        return httpx.Response(200, json={"id": 43})

    comments = [
        ReviewComment(path="src/a.py", line=10, body="Finding one"),
        ReviewComment(path="src/b.py", line=20, body="Finding two"),
    ]
    with GitHubClient("ghp_token", transport=httpx.MockTransport(handler)) as client:
        result = client.post_review("acme/repo", 5, "sha123", "", comments)

    assert result == {"id": 43}
    assert len(sent_payloads) == 2
    assert sent_payloads[1]["comments"] == []
    assert "`src/a.py:10`: Finding one" in sent_payloads[1]["body"]
    assert "`src/b.py:20`: Finding two" in sent_payloads[1]["body"]


def test_retries_on_5xx_with_exponential_backoff() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(503, json={"message": "Service Unavailable"})
        return httpx.Response(200, json=[])

    with GitHubClient(
        "ghp_token",
        max_retries=3,
        backoff_base=1.0,
        sleep_fn=sleeps.append,
        transport=httpx.MockTransport(handler),
    ) as client:
        files = client.get_pr_files("acme/repo", 1)

    assert files == []
    assert attempts == 3
    assert sleeps == [1.0, 2.0]


def test_retries_on_secondary_rate_limit_and_respects_retry_after() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                403,
                headers={"Retry-After": "7"},
                json={"message": "You have exceeded a secondary rate limit."},
            )
        if attempts == 2:
            return httpx.Response(
                429,
                headers={"Retry-After": "3"},
                json={"message": "Too Many Requests"},
            )
        return httpx.Response(200, json=[])

    with GitHubClient(
        "ghp_token",
        max_retries=3,
        sleep_fn=sleeps.append,
        transport=httpx.MockTransport(handler),
    ) as client:
        files = client.get_pr_files("acme/repo", 1)

    assert files == []
    assert attempts == 3
    assert sleeps == [7.0, 3.0]


def test_timeout_retries_then_raises_without_leaking_token() -> None:
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with GitHubClient(
        "ghp_super_secret",
        max_retries=2,
        backoff_base=0.5,
        sleep_fn=sleeps.append,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubAPIError) as exc_info:
            client.get_pr_files("acme/repo", 1)

    assert sleeps == [0.5, 1.0]
    assert "ghp_super_secret" not in str(exc_info.value)


def test_404_raises_immediately_without_retry() -> None:
    sleeps: list[float] = []
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(404, json={"message": "Not Found"})

    with GitHubClient(
        "ghp_token",
        sleep_fn=sleeps.append,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubAPIError) as exc_info:
            client.get_pr_files("acme/repo", 999)

    assert attempts == 1
    assert sleeps == []
    assert exc_info.value.status_code == 404


def test_github_client_helpers_cover_rate_limit_and_422_variants() -> None:
    assert _parse_retry_after("   ") is None
    assert _parse_retry_after("not-a-date") is None
    assert _parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0

    rate_limit_header = httpx.Response(
        403,
        headers={"X-RateLimit-Remaining": "0"},
        text="forbidden",
    )
    assert _is_rate_limit_response(rate_limit_header) is True

    comments = [
        ReviewComment(path="a.py", line=10, body="first"),
        ReviewComment(path="b.py", line=25, body="second"),
    ]
    payload = {
        "errors": [
            "comments[0].line could not be resolved",
            {"path": "b.py", "line": 25},
        ]
    }
    assert _extract_invalid_comment_indices(payload, comments) == {0, 1}
    assert _extract_invalid_comment_indices("unexpected", comments) == set()
    assert _append_fallback_comments("Summary", []) == "Summary"
    with_fallback = _append_fallback_comments("Summary", [comments[0]])
    assert "`a.py:10`: first" in with_fallback
