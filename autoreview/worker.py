"""Background review job execution."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewJob:
    """Payload describing a pull request review queued for background execution."""

    delivery_id: str
    repo_full_name: str
    pr_number: int
    head_sha: str
    # Never expose tokens in repr or logs.
    github_token: str = field(repr=False)
    title: str
    author: str
    installation_id: int | None = None


def process_review_job(job: ReviewJob) -> None:
    """Stub background worker handler that logs the queued review job."""
    logger.info(
        "Queued review job delivery_id=%s repo=%s pr=%d head_sha=%s author=%s",
        job.delivery_id,
        job.repo_full_name,
        job.pr_number,
        job.head_sha,
        job.author,
    )


class ReviewWorker:
    """Bounded thread-pool executor for running pull request review jobs."""

    def __init__(
        self,
        max_workers: int = 2,
        handler: Callable[[ReviewJob], None] | None = None,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self._max_workers = max_workers
        self._handler = handler if handler is not None else process_review_job
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="autoreview-worker",
        )

    @property
    def max_workers(self) -> int:
        """Return the configured maximum worker thread count."""
        return self._max_workers

    def _run(self, job: ReviewJob) -> None:
        try:
            self._handler(job)
        except Exception:
            # Catch and log here because webhook callers do not await the Future.
            logger.exception(
                "Review job failed delivery_id=%s repo=%s pr=%d",
                job.delivery_id,
                job.repo_full_name,
                job.pr_number,
            )

    def submit(self, job: ReviewJob) -> Future[None]:
        """Submit a ReviewJob to the bounded executor without blocking."""
        return self._executor.submit(self._run, job)

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the underlying thread pool."""
        self._executor.shutdown(wait=wait)
