"""Background review job execution connecting GitHub, LLM, and storage."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from autoreview.config import AppConfig, load_config
from autoreview.github_client import GitHubClient
from autoreview.llm.base import LLMClient
from autoreview.llm.factory import create_llm_client
from autoreview.reviewer import review_pr_files
from autoreview.storage import InMemoryReviewStorage, ReviewRecord, ReviewStorage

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


def _redact_secrets(text: str, *secrets: str) -> str:
    """Scrub sensitive tokens from logged or persisted error messages."""
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _save_record_safely(storage: ReviewStorage, record: ReviewRecord) -> None:
    """Persist a ReviewRecord without allowing storage failures to escape."""
    try:
        storage.save_review(record)
    except Exception:
        logger.exception(
            "Failed to persist review record delivery_id=%s status=%s",
            record.delivery_id,
            record.status,
        )


def process_review_job(
    job: ReviewJob,
    *,
    config: AppConfig | None = None,
    storage: ReviewStorage | None = None,
    github_client_factory: Callable[[str], GitHubClient] | None = None,
    llm_factory: Callable[[AppConfig], LLMClient] | None = None,
) -> None:
    """Execute the full pull request review pipeline for a single ReviewJob."""
    resolved_config = config if config is not None else load_config(testing=True)
    resolved_storage = storage if storage is not None else InMemoryReviewStorage()
    gh_factory = (
        github_client_factory if github_client_factory is not None else GitHubClient
    )
    resolved_llm_factory = llm_factory if llm_factory is not None else create_llm_client

    started = time.perf_counter()

    try:
        if resolved_storage.has_successful_review(
            job.repo_full_name,
            job.pr_number,
            job.head_sha,
        ):
            logger.info(
                "Skipping duplicate review for already-reviewed head SHA "
                "delivery_id=%s repo=%s pr=%d head_sha=%s",
                job.delivery_id,
                job.repo_full_name,
                job.pr_number,
                job.head_sha,
            )
            return

        logger.info(
            "Starting review job delivery_id=%s repo=%s pr=%d head_sha=%s author=%s",
            job.delivery_id,
            job.repo_full_name,
            job.pr_number,
            job.head_sha,
            job.author,
        )

        with gh_factory(job.github_token) as github_client:
            pr_files = github_client.get_pr_files(job.repo_full_name, job.pr_number)
            llm = resolved_llm_factory(resolved_config)
            outcome = review_pr_files(pr_files, llm, resolved_config)

            if not outcome.reviewed_files and outcome.failed_files:
                error_detail = "; ".join(
                    f"{failed.filename}: {failed.reason}"
                    for failed in outcome.failed_files
                )
                safe_error = _redact_secrets(
                    error_detail,
                    job.github_token,
                    resolved_config.llm_api_key,
                )
                logger.error(
                    "Review job failed all files delivery_id=%s repo=%s pr=%d: %s",
                    job.delivery_id,
                    job.repo_full_name,
                    job.pr_number,
                    safe_error,
                )
                _save_record_safely(
                    resolved_storage,
                    ReviewRecord(
                        delivery_id=job.delivery_id,
                        repo_full_name=job.repo_full_name,
                        pr_number=job.pr_number,
                        head_sha=job.head_sha,
                        title=job.title,
                        author=job.author,
                        status="failed",
                        error_message=safe_error,
                        model_used=outcome.model_used,
                        duration_seconds=time.perf_counter() - started,
                        reviewed_files_count=0,
                        skipped_files_count=len(outcome.skipped_files),
                        failed_files_count=len(outcome.failed_files),
                        inline_comments_count=0,
                    ),
                )
                return

            github_client.post_review(
                job.repo_full_name,
                job.pr_number,
                job.head_sha,
                outcome.summary_body,
                outcome.comments,
            )

        total_duration = time.perf_counter() - started
        _save_record_safely(
            resolved_storage,
            ReviewRecord(
                delivery_id=job.delivery_id,
                repo_full_name=job.repo_full_name,
                pr_number=job.pr_number,
                head_sha=job.head_sha,
                title=job.title,
                author=job.author,
                status="success",
                summary=outcome.summary_body,
                findings=tuple(outcome.findings),
                model_used=outcome.model_used,
                duration_seconds=total_duration,
                reviewed_files_count=len(outcome.reviewed_files),
                skipped_files_count=len(outcome.skipped_files),
                failed_files_count=len(outcome.failed_files),
                inline_comments_count=len(outcome.comments),
            ),
        )
        logger.info(
            "Completed review job delivery_id=%s repo=%s pr=%d findings=%d "
            "inline_comments=%d duration=%.2fs",
            job.delivery_id,
            job.repo_full_name,
            job.pr_number,
            len(outcome.findings),
            len(outcome.comments),
            total_duration,
        )
    except Exception as exc:
        total_duration = time.perf_counter() - started
        safe_error = _redact_secrets(
            str(exc) or type(exc).__name__,
            job.github_token,
            resolved_config.llm_api_key,
        )
        logger.exception(
            "Review job failed delivery_id=%s repo=%s pr=%d head_sha=%s",
            job.delivery_id,
            job.repo_full_name,
            job.pr_number,
            job.head_sha,
        )
        _save_record_safely(
            resolved_storage,
            ReviewRecord(
                delivery_id=job.delivery_id,
                repo_full_name=job.repo_full_name,
                pr_number=job.pr_number,
                head_sha=job.head_sha,
                title=job.title,
                author=job.author,
                status="failed",
                error_message=safe_error,
                duration_seconds=total_duration,
            ),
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
