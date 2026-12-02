"""Pull request review orchestration, severity filtering, and summary builder."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from autoreview.config import AppConfig
from autoreview.diff_parser import SkippedFile, filter_and_parse_files
from autoreview.github_client import PRFile, ReviewComment
from autoreview.llm.base import LLMClient, LLMError
from autoreview.models import Finding

logger = logging.getLogger(__name__)

_SEVERITY_RANK: dict[str, int] = {
    "info": 1,
    "nit": 1,
    "minor": 2,
    "major": 3,
    "critical": 4,
}

_LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".sql": "sql",
    ".sh": "shell",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".md": "markdown",
}


@dataclass(frozen=True)
class FailedFileReview:
    """File whose LLM review failed and must be reported as not reviewed."""

    filename: str
    reason: str


@dataclass(frozen=True)
class PRReviewOutcome:
    """Aggregated pull request review result ready for posting and storage."""

    summary_body: str
    comments: list[ReviewComment]
    findings: list[Finding]
    reviewed_files: list[str]
    failed_files: list[FailedFileReview]
    skipped_files: list[SkippedFile]


def _language_hint(filename: str) -> str | None:
    suffix = PurePosixPath(filename).suffix.lower()
    return _LANGUAGE_BY_SUFFIX.get(suffix)


def _format_comment_body(finding: Finding) -> str:
    header = (
        f"**[{finding.severity.value.upper()}] {finding.title}** "
        f"(`{finding.category.value}`)"
    )
    parts = [header, "", finding.message]
    if finding.suggestion:
        parts.extend(["", f"Suggestion: {finding.suggestion}"])
    return "\n".join(parts)


def _build_summary_body(
    *,
    reviewed_files: Sequence[str],
    file_summaries: Sequence[tuple[str, str]],
    failed_files: Sequence[FailedFileReview],
    skipped_files: Sequence[SkippedFile],
    kept_findings: Sequence[Finding],
    off_diff_findings: Sequence[Finding],
) -> str:
    lines: list[str] = []

    if failed_files:
        if not reviewed_files:
            lines.append(
                f"AutoReview incomplete: {len(failed_files)} file(s) not reviewed "
                "due to LLM errors."
            )
        else:
            lines.append(
                f"AutoReview reviewed {len(reviewed_files)} file(s) "
                f"({len(kept_findings)} finding(s)); "
                f"{len(failed_files)} file(s) not reviewed due to LLM errors."
            )
    elif not kept_findings:
        lines.append(
            f"AutoReview reviewed {len(reviewed_files)} file(s): no issues found."
        )
    else:
        lines.append(
            f"AutoReview reviewed {len(reviewed_files)} file(s) and found "
            f"{len(kept_findings)} issue(s)."
        )

    if file_summaries:
        lines.append("")
        lines.append("### Reviewed files")
        for filename, summary in file_summaries:
            lines.append(f"- `{filename}`: {summary}")

    if failed_files:
        lines.append("")
        lines.append("### Not reviewed")
        for failed in failed_files:
            lines.append(f"- `{failed.filename}`: not reviewed ({failed.reason})")

    if off_diff_findings:
        lines.append("")
        lines.append("### Additional findings (line outside diff hunks)")
        for finding in off_diff_findings:
            lines.append(
                f"- `{finding.file}:{finding.line}` "
                f"[{finding.severity.value}] **{finding.title}**: {finding.message}"
            )

    if skipped_files:
        lines.append("")
        lines.append("### Skipped files")
        for skipped in skipped_files:
            lines.append(f"- `{skipped.filename}`: {skipped.reason}")

    return "\n".join(lines)


def review_pr_files(
    files: Sequence[PRFile],
    llm: LLMClient,
    config: AppConfig,
) -> PRReviewOutcome:
    """Filter, parse, and review PR files, marking failed LLM calls not reviewed."""
    parsed_files, skipped_files = filter_and_parse_files(
        files,
        max_patch_lines=config.max_patch_lines,
    )

    if len(parsed_files) > config.max_files_per_review:
        excess = parsed_files[config.max_files_per_review :]
        parsed_files = parsed_files[: config.max_files_per_review]
        for extra in excess:
            skipped_files.append(
                SkippedFile(
                    filename=extra.filename,
                    reason=(
                        f"exceeded MAX_FILES_PER_REVIEW ({config.max_files_per_review})"
                    ),
                )
            )

    min_rank = _SEVERITY_RANK[config.min_severity_to_post]
    reviewed_files: list[str] = []
    file_summaries: list[tuple[str, str]] = []
    failed_files: list[FailedFileReview] = []
    kept_findings: list[Finding] = []
    off_diff_findings: list[Finding] = []
    comments: list[ReviewComment] = []

    for parsed_file in parsed_files:
        try:
            result = llm.review_file(
                parsed_file.filename,
                parsed_file.parsed_patch.annotated_patch,
                language_hint=_language_hint(parsed_file.filename),
            )
        except LLMError as exc:
            logger.warning(
                "LLM review failed for %s; marking file not reviewed: %s",
                parsed_file.filename,
                exc,
            )
            failed_files.append(
                FailedFileReview(filename=parsed_file.filename, reason=str(exc))
            )
            continue
        except Exception as exc:
            logger.exception(
                "Unexpected error reviewing %s; marking file not reviewed",
                parsed_file.filename,
            )
            failed_files.append(
                FailedFileReview(
                    filename=parsed_file.filename,
                    reason=f"unexpected error: {type(exc).__name__}",
                )
            )
            continue

        if getattr(llm, "last_validation_error", None) is not None:
            failed_files.append(
                FailedFileReview(
                    filename=parsed_file.filename,
                    reason="invalid JSON returned by LLM",
                )
            )
            continue

        reviewed_files.append(parsed_file.filename)
        if result.summary.strip():
            file_summaries.append((parsed_file.filename, result.summary.strip()))

        for raw_finding in result.findings:
            finding = raw_finding.model_copy(update={"file": parsed_file.filename})
            if _SEVERITY_RANK[finding.severity.value] < min_rank:
                continue

            kept_findings.append(finding)
            if finding.line in parsed_file.parsed_patch.valid_lines:
                comments.append(
                    ReviewComment(
                        path=parsed_file.filename,
                        line=finding.line,
                        body=_format_comment_body(finding),
                        side="RIGHT",
                    )
                )
            else:
                off_diff_findings.append(finding)

    summary_body = _build_summary_body(
        reviewed_files=reviewed_files,
        file_summaries=file_summaries,
        failed_files=failed_files,
        skipped_files=skipped_files,
        kept_findings=kept_findings,
        off_diff_findings=off_diff_findings,
    )

    return PRReviewOutcome(
        summary_body=summary_body,
        comments=comments,
        findings=kept_findings,
        reviewed_files=reviewed_files,
        failed_files=failed_files,
        skipped_files=skipped_files,
    )
