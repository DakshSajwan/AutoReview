"""GitHub REST API client for fetching PR files and posting reviews."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = "https://api.github.com"
_DEFAULT_TIMEOUT_SECONDS = 20.0
_DEFAULT_USER_AGENT = "AutoReview/0.1"
_GITHUB_API_VERSION = "2022-11-28"
_COMMENT_INDEX_RE = re.compile(r"comments\[(\d+)\]")


class GitHubAPIError(RuntimeError):
    """Raised when a GitHub API request fails after bounded retries."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class PRFile:
    """File metadata and unified diff patch returned by GitHub's PR files API."""

    filename: str
    status: str
    patch: str | None = None
    additions: int = 0
    deletions: int = 0
    previous_filename: str | None = None


@dataclass(frozen=True)
class ReviewComment:
    """Inline pull request review comment targeting a right-side diff line."""

    path: str
    line: int
    body: str
    side: str = "RIGHT"


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into delay seconds."""
    if not header_value:
        return None
    stripped = header_value.strip()
    if not stripped:
        return None

    try:
        return max(0.0, float(stripped))
    except ValueError:
        pass

    try:
        retry_at = parsedate_to_datetime(stripped)
    except (TypeError, ValueError):
        return None

    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    delta = (retry_at - datetime.now(UTC)).total_seconds()
    return max(0.0, delta)


def _is_rate_limit_response(response: httpx.Response) -> bool:
    """Return True for primary or secondary GitHub rate-limit responses."""
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False

    if response.headers.get("Retry-After"):
        return True
    if response.headers.get("X-RateLimit-Remaining") == "0":
        return True

    body_lower = response.text.lower()
    return "secondary rate limit" in body_lower or "rate limit" in body_lower


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _is_invalid_comment_422(response: httpx.Response) -> bool:
    """Check whether a 422 response indicates invalid inline comment line/path."""
    if response.status_code != 422:
        return False

    body_lower = response.text.lower()
    indicators = (
        "line",
        "could not be resolved",
        "pull_request_review_thread",
        "pullrequestreviewcomment",
        "comment",
        "path",
    )
    return any(token in body_lower for token in indicators)


def _extract_invalid_comment_indices(
    payload: Any,
    comments: Sequence[ReviewComment],
) -> set[int]:
    """Identify specific failing comment indices from a GitHub 422 error payload."""
    if not isinstance(payload, dict):
        return set()

    errors = payload.get("errors")
    if not isinstance(errors, list):
        return set()

    invalid_indices: set[int] = set()
    for err in errors:
        if isinstance(err, str):
            for match in _COMMENT_INDEX_RE.finditer(err):
                idx = int(match.group(1))
                if 0 <= idx < len(comments):
                    invalid_indices.add(idx)
            continue

        if not isinstance(err, dict):
            continue

        raw_index = err.get("index")
        if isinstance(raw_index, int) and not isinstance(raw_index, bool):
            if 0 <= raw_index < len(comments):
                invalid_indices.add(raw_index)

        field = err.get("field")
        if isinstance(field, str):
            for match in _COMMENT_INDEX_RE.finditer(field):
                idx = int(match.group(1))
                if 0 <= idx < len(comments):
                    invalid_indices.add(idx)

        err_path = err.get("path")
        err_line = err.get("line")
        if isinstance(err_path, str) and isinstance(err_line, int):
            for idx, comment in enumerate(comments):
                if comment.path == err_path and comment.line == err_line:
                    invalid_indices.add(idx)

    return invalid_indices


def _append_fallback_comments(
    body: str,
    dropped_comments: Sequence[ReviewComment],
) -> str:
    """Append dropped inline comments as a plain list so findings are never lost."""
    if not dropped_comments:
        return body

    lines = ["Additional review comments (could not be attached inline):"]
    for comment in dropped_comments:
        lines.append(f"- `{comment.path}:{comment.line}`: {comment.body}")
    fallback_section = "\n".join(lines)

    stripped_body = body.rstrip()
    if not stripped_body:
        return fallback_section
    return f"{stripped_body}\n\n{fallback_section}"


def _normalize_comments(
    comments: Sequence[ReviewComment | Mapping[str, Any]],
) -> list[ReviewComment]:
    normalized: list[ReviewComment] = []
    for item in comments:
        if isinstance(item, ReviewComment):
            normalized.append(
                ReviewComment(
                    path=item.path,
                    line=item.line,
                    body=item.body,
                    side="RIGHT",
                )
            )
        else:
            normalized.append(
                ReviewComment(
                    path=str(item["path"]),
                    line=int(item["line"]),
                    body=str(item["body"]),
                    side="RIGHT",
                )
            )
    return normalized


class GitHubClient:
    """Synchronous GitHub REST API client with timeouts and bounded retries."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = _DEFAULT_BASE_URL,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not token or not token.strip():
            raise ValueError("GitHub token must be a non-empty string")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")

        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._sleep = sleep_fn
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": _GITHUB_API_VERSION,
                "User-Agent": _DEFAULT_USER_AGENT,
            },
            timeout=httpx.Timeout(timeout),
            transport=transport,
        )

    def close(self) -> None:
        """Close the underlying httpx client."""
        self._client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _compute_delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None:
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            if retry_after is not None:
                return retry_after
        return self._backoff_base * (2**attempt)

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        last_error: Exception | None = None

        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    raise GitHubAPIError(
                        f"GitHub request failed after retries: {exc}"
                    ) from exc
                delay = self._compute_delay(attempt, None)
                logger.warning(
                    "GitHub transport error on %s %s; retrying in %.2fs",
                    method,
                    url,
                    delay,
                )
                self._sleep(delay)
                continue

            is_server_error = 500 <= response.status_code < 600
            if is_server_error or _is_rate_limit_response(response):
                if attempt >= self._max_retries:
                    raise GitHubAPIError(
                        f"GitHub API returned {response.status_code} after retries",
                        status_code=response.status_code,
                    )
                delay = self._compute_delay(attempt, response)
                logger.warning(
                    "GitHub API %d on %s %s; retrying in %.2fs",
                    response.status_code,
                    method,
                    url,
                    delay,
                )
                self._sleep(delay)
                continue

            return response

        raise GitHubAPIError(
            f"GitHub request exhausted retries: {last_error}"
        ) from last_error

    def get_pr_files(self, repo: str, pr_number: int) -> list[PRFile]:
        """Fetch all changed files for a pull request across paginated responses."""
        if not repo or "/" not in repo:
            raise ValueError("repo must be in 'owner/name' format")
        if pr_number < 1:
            raise ValueError("pr_number must be positive")

        files: list[PRFile] = []
        next_url: str | None = f"/repos/{repo}/pulls/{pr_number}/files"
        next_params: Mapping[str, Any] | None = {"per_page": 100, "page": 1}

        while next_url is not None:
            response = self._request("GET", next_url, params=next_params)
            if response.status_code >= 400:
                raise GitHubAPIError(
                    f"Failed to fetch PR files for {repo}#{pr_number}: "
                    f"HTTP {response.status_code}",
                    status_code=response.status_code,
                )

            payload = _safe_json(response)
            if not isinstance(payload, list):
                raise GitHubAPIError(
                    f"Unexpected PR files response format for {repo}#{pr_number}",
                    status_code=response.status_code,
                )

            for item in payload:
                if not isinstance(item, dict):
                    continue
                files.append(
                    PRFile(
                        filename=str(item["filename"]),
                        status=str(item["status"]),
                        patch=item.get("patch"),
                        additions=int(item.get("additions", 0)),
                        deletions=int(item.get("deletions", 0)),
                        previous_filename=item.get("previous_filename"),
                    )
                )

            next_link = response.links.get("next")
            if isinstance(next_link, dict) and isinstance(next_link.get("url"), str):
                next_url = next_link["url"]
                # Link URL already includes query parameters (page, per_page).
                next_params = None
            else:
                next_url = None

        return files

    def post_review(
        self,
        repo: str,
        pr_number: int,
        commit_id: str,
        body: str,
        comments: Sequence[ReviewComment | Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Submit a pull request review, falling back to body text on 422 line errors.

        If GitHub rejects inline comments with HTTP 422, retries once with the
        invalid inline comments moved into the review body as a plain list so
        no findings are lost silently.
        """
        if not repo or "/" not in repo:
            raise ValueError("repo must be in 'owner/name' format")
        if pr_number < 1:
            raise ValueError("pr_number must be positive")
        if not commit_id or not commit_id.strip():
            raise ValueError("commit_id must be a non-empty string")

        normalized = _normalize_comments(comments)
        endpoint = f"/repos/{repo}/pulls/{pr_number}/reviews"

        def _build_payload(
            review_body: str,
            inline_comments: Sequence[ReviewComment],
        ) -> dict[str, Any]:
            return {
                "commit_id": commit_id,
                "body": review_body,
                "event": "COMMENT",
                "comments": [
                    {
                        "path": comment.path,
                        "line": comment.line,
                        "side": "RIGHT",
                        "body": comment.body,
                    }
                    for comment in inline_comments
                ],
            }

        response = self._request(
            "POST",
            endpoint,
            json_body=_build_payload(body, normalized),
        )

        if (
            response.status_code == 422
            and normalized
            and _is_invalid_comment_422(response)
        ):
            error_payload = _safe_json(response)
            invalid_indices = _extract_invalid_comment_indices(
                error_payload,
                normalized,
            )

            if invalid_indices:
                kept = [
                    comment
                    for idx, comment in enumerate(normalized)
                    if idx not in invalid_indices
                ]
                dropped = [
                    comment
                    for idx, comment in enumerate(normalized)
                    if idx in invalid_indices
                ]
            else:
                # When GitHub omits per-comment indices, move all inline comments
                # into the body so none are dropped silently on retry.
                kept = []
                dropped = normalized

            logger.warning(
                "GitHub returned 422 for %d inline comment(s) on %s#%d; "
                "retrying once with fallback in review body",
                len(dropped),
                repo,
                pr_number,
            )
            fallback_body = _append_fallback_comments(body, dropped)
            response = self._request(
                "POST",
                endpoint,
                json_body=_build_payload(fallback_body, kept),
            )

        if response.status_code >= 400:
            raise GitHubAPIError(
                f"Failed to post PR review for {repo}#{pr_number}: "
                f"HTTP {response.status_code}",
                status_code=response.status_code,
            )

        parsed = _safe_json(response)
        return parsed if isinstance(parsed, dict) else {}
