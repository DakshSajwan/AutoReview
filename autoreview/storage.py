"""Persistence interface stub and thread-safe in-memory storage implementation."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol

from autoreview.models import Finding

ReviewStatus = Literal["success", "failed"]


@dataclass(frozen=True)
class ReviewRecord:
    """Persisted record of a pull request review attempt."""

    delivery_id: str
    repo_full_name: str
    pr_number: int
    head_sha: str
    title: str
    author: str
    status: ReviewStatus
    summary: str | None = None
    error_message: str | None = None
    findings: tuple[Finding, ...] = ()
    model_used: str | None = None
    duration_seconds: float = 0.0
    reviewed_files_count: int = 0
    skipped_files_count: int = 0
    failed_files_count: int = 0
    inline_comments_count: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class ReviewStorage(Protocol):
    """Storage interface for persisting and querying pull request reviews."""

    def has_successful_review(
        self,
        repo_full_name: str,
        pr_number: int,
        head_sha: str,
    ) -> bool:
        """Return True if (repo, PR, head_sha) was already reviewed successfully."""

    def save_review(self, record: ReviewRecord) -> None:
        """Persist a review outcome record."""

    def list_reviews(self) -> list[ReviewRecord]:
        """Return persisted review records ordered newest-first."""


class InMemoryReviewStorage:
    """Thread-safe in-memory ReviewStorage stub until SQLite persistence lands."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[ReviewRecord] = []
        self._successful_keys: set[tuple[str, int, str]] = set()

    def has_successful_review(
        self,
        repo_full_name: str,
        pr_number: int,
        head_sha: str,
    ) -> bool:
        key = (repo_full_name, pr_number, head_sha)
        with self._lock:
            return key in self._successful_keys

    def save_review(self, record: ReviewRecord) -> None:
        with self._lock:
            self._records.append(record)
            if record.status == "success":
                self._successful_keys.add(
                    (record.repo_full_name, record.pr_number, record.head_sha)
                )

    def list_reviews(self) -> list[ReviewRecord]:
        with self._lock:
            return list(reversed(self._records))
