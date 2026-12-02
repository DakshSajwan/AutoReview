"""Pull request review orchestration, post-processing, and summary builder."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import PurePosixPath

from autoreview.config import AppConfig
from autoreview.diff_parser import ParsedFileDiff, SkippedFile, filter_and_parse_files
from autoreview.github_client import PRFile, ReviewComment
from autoreview.llm.base import LLMClient, LLMError
from autoreview.models import Finding, ReviewResult, Severity

logger = logging.getLogger(__name__)

MAX_INLINE_COMMENTS = 30
DEFAULT_REVIEW_CONCURRENCY = 4

_SEVERITY_RANK: dict[str, int] = {
    "info": 1,
    "nit": 1,
    "minor": 2,
    "major": 3,
    "critical": 4,
}

_SEVERITY_BADGE: dict[Severity, str] = {
    Severity.CRITICAL: "🔴 **CRITICAL**",
    Severity.MAJOR: "🟠 **MAJOR**",
    Severity.MINOR: "🟡 **MINOR**",
    Severity.INFO: "🔵 **INFO**",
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

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")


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
    overflow_findings: list[Finding]
    reviewed_files: list[str]
    failed_files: list[FailedFileReview]
    skipped_files: list[SkippedFile]
    model_used: str
    duration_seconds: float


@dataclass(frozen=True)
class _FileReviewOutput:
    """Internal result returned by a single concurrent file review worker."""

    parsed_file: ParsedFileDiff
    result: ReviewResult | None = None
    failure_reason: str | None = None
    model_used: str | None = None


def _language_hint(filename: str) -> str | None:
    suffix = PurePosixPath(filename).suffix.lower()
    return _LANGUAGE_BY_SUFFIX.get(suffix)


def _normalize_text(text: str) -> str:
    cleaned = _NON_ALNUM_RE.sub(" ", text.lower())
    return " ".join(cleaned.split())


def _are_near_identical(first: Finding, second: Finding) -> bool:
    """Determine if two findings on the same file and line describe the same issue."""
    if first.file != second.file or first.line != second.line:
        return False

    title_a = _normalize_text(first.title)
    title_b = _normalize_text(second.title)
    if title_a == title_b:
        return True
    if SequenceMatcher(None, title_a, title_b).ratio() >= 0.80:
        return True

    msg_a = _normalize_text(first.message)
    msg_b = _normalize_text(second.message)
    if (
        first.category == second.category
        and SequenceMatcher(None, msg_a, msg_b).ratio() >= 0.80
    ):
        return True

    combined_a = f"{title_a} {msg_a}"
    combined_b = f"{title_b} {msg_b}"
    return SequenceMatcher(None, combined_a, combined_b).ratio() >= 0.85


def _deduplicate_findings(findings: Sequence[Finding]) -> list[Finding]:
    """Deduplicate near-identical findings on the same line, keeping strongest."""
    # Evaluate higher-severity and suggestion-bearing findings first so they survive.
    prioritized = sorted(
        findings,
        key=lambda f: (
            -_SEVERITY_RANK[f.severity.value],
            0 if (f.suggestion and f.suggestion.strip()) else 1,
        ),
    )

    deduped: list[Finding] = []
    by_line: dict[tuple[str, int], list[Finding]] = {}

    for candidate in prioritized:
        key = (candidate.file, candidate.line)
        existing = by_line.get(key, [])
        if any(_are_near_identical(candidate, prior) for prior in existing):
            continue
        deduped.append(candidate)
        by_line.setdefault(key, []).append(candidate)

    return deduped


def _sort_findings(findings: Sequence[Finding]) -> list[Finding]:
    """Sort findings by severity descending, then filename, then line number."""
    return sorted(
        findings,
        key=lambda f: (
            -_SEVERITY_RANK[f.severity.value],
            f.file,
            f.line,
            f.title,
        ),
    )


def _format_comment_body(finding: Finding) -> str:
    """Format an inline comment with emoji severity badge, category, and suggestion."""
    badge = _SEVERITY_BADGE[finding.severity]
    header = f"{badge} | `{finding.category.value}` — **{finding.title}**"
    parts = [header, "", finding.message]
    if finding.suggestion and finding.suggestion.strip():
        parts.extend(
            [
                "",
                "<details>",
                "<summary>Suggestion</summary>",
                "",
                finding.suggestion.strip(),
                "",
                "</details>",
            ]
        )
    return "\n".join(parts)


def _format_severity_counts(findings: Sequence[Finding]) -> str:
    counts = Counter(finding.severity for finding in findings)
    return (
        f"🔴 Critical: {counts[Severity.CRITICAL]} | "
        f"🟠 Major: {counts[Severity.MAJOR]} | "
        f"🟡 Minor: {counts[Severity.MINOR]} | "
        f"🔵 Info: {counts[Severity.INFO]}"
    )


def _format_overflow_item(finding: Finding) -> str:
    badge = _SEVERITY_BADGE[finding.severity]
    line = (
        f"- {badge} `{finding.file}:{finding.line}` (`{finding.category.value}`) "
        f"**{finding.title}**: {finding.message}"
    )
    if finding.suggestion and finding.suggestion.strip():
        line += f"\n  > Suggestion: {finding.suggestion.strip()}"
    return line


def _build_summary_body(
    *,
    reviewed_files: Sequence[str],
    file_summaries: Sequence[tuple[str, str]],
    failed_files: Sequence[FailedFileReview],
    skipped_files: Sequence[SkippedFile],
    kept_findings: Sequence[Finding],
    overflow_findings: Sequence[Finding],
    max_inline_comments: int,
    model_used: str,
    duration_seconds: float,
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
        if reviewed_files:
            lines.append(
                f"No issues found across {len(reviewed_files)} reviewed file(s)."
            )
        else:
            lines.append("No issues found (no reviewable code files changed).")
    else:
        lines.append(
            f"AutoReview reviewed {len(reviewed_files)} file(s) and found "
            f"{len(kept_findings)} issue(s)."
        )

    if kept_findings:
        lines.append("")
        counts_line = _format_severity_counts(kept_findings)
        lines.append(f"**Findings by severity:** {counts_line}")

    if file_summaries:
        lines.append("")
        lines.append("### Summary")
        for filename, summary in file_summaries:
            lines.append(f"- `{filename}`: {summary}")

    if overflow_findings:
        lines.append("")
        lines.append(
            "### Additional findings "
            f"(inline comment limit of {max_inline_comments} reached)"
        )
        for finding in overflow_findings:
            lines.append(_format_overflow_item(finding))

    if failed_files:
        lines.append("")
        lines.append("### Not reviewed")
        for failed in failed_files:
            lines.append(f"- `{failed.filename}`: not reviewed ({failed.reason})")

    if skipped_files:
        lines.append("")
        lines.append("### Skipped files")
        for skipped in skipped_files:
            lines.append(f"- `{skipped.filename}`: {skipped.reason}")

    lines.append("")
    lines.append("---")
    lines.append(f"_Reviewed with `{model_used}` in {duration_seconds:.2f}s._")
    return "\n".join(lines)


def _review_single_file(
    parsed_file: ParsedFileDiff,
    llm: LLMClient,
) -> _FileReviewOutput:
    """Run LLM review for one parsed file, isolating failures."""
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
        return _FileReviewOutput(parsed_file=parsed_file, failure_reason=str(exc))
    except Exception as exc:
        logger.exception(
            "Unexpected error reviewing %s; marking file not reviewed",
            parsed_file.filename,
        )
        return _FileReviewOutput(
            parsed_file=parsed_file,
            failure_reason=f"unexpected error: {type(exc).__name__}",
        )

    if getattr(llm, "last_validation_error", None) is not None:
        return _FileReviewOutput(
            parsed_file=parsed_file,
            failure_reason="invalid JSON returned by LLM",
        )

    model_used = getattr(llm, "last_model_used", None)
    return _FileReviewOutput(
        parsed_file=parsed_file,
        result=result,
        model_used=model_used if isinstance(model_used, str) and model_used else None,
    )


def review_pr_files(
    files: Sequence[PRFile],
    llm: LLMClient,
    config: AppConfig,
    *,
    max_concurrency: int = DEFAULT_REVIEW_CONCURRENCY,
    max_inline_comments: int = MAX_INLINE_COMMENTS,
) -> PRReviewOutcome:
    """Filter, concurrently review, post-process, and format PR file reviews."""
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    if max_inline_comments < 0:
        raise ValueError("max_inline_comments must be non-negative")

    started = time.perf_counter()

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

    file_outputs: list[_FileReviewOutput] = []
    if parsed_files:
        worker_count = min(max_concurrency, len(parsed_files))
        if worker_count == 1:
            file_outputs = [_review_single_file(pf, llm) for pf in parsed_files]
        else:
            with ThreadPoolExecutor(
                max_workers=worker_count,
                thread_name_prefix="autoreview-file",
            ) as executor:
                # executor.map preserves parsed_files order across concurrent futures.
                file_outputs = list(
                    executor.map(
                        lambda pf: _review_single_file(pf, llm),
                        parsed_files,
                    )
                )

    min_rank = _SEVERITY_RANK[config.min_severity_to_post]
    reviewed_files: list[str] = []
    file_summaries: list[tuple[str, str]] = []
    failed_files: list[FailedFileReview] = []
    raw_valid_findings: list[Finding] = []
    models_seen: list[str] = []

    for output in file_outputs:
        filename = output.parsed_file.filename
        if output.failure_reason is not None or output.result is None:
            failed_files.append(
                FailedFileReview(
                    filename=filename,
                    reason=output.failure_reason or "unknown review error",
                )
            )
            continue

        reviewed_files.append(filename)
        if output.model_used and output.model_used not in models_seen:
            models_seen.append(output.model_used)
        if output.result.summary.strip():
            file_summaries.append((filename, output.result.summary.strip()))

        valid_lines = output.parsed_file.parsed_patch.valid_lines
        for raw_finding in output.result.findings:
            finding = raw_finding.model_copy(update={"file": filename})
            if finding.line not in valid_lines:
                continue
            if _SEVERITY_RANK[finding.severity.value] < min_rank:
                continue
            raw_valid_findings.append(finding)

    deduped_findings = _deduplicate_findings(raw_valid_findings)
    sorted_findings = _sort_findings(deduped_findings)

    inline_findings = sorted_findings[:max_inline_comments]
    overflow_findings = sorted_findings[max_inline_comments:]
    comments = [
        ReviewComment(
            path=finding.file,
            line=finding.line,
            body=_format_comment_body(finding),
            side="RIGHT",
        )
        for finding in inline_findings
    ]

    if models_seen:
        model_used = ", ".join(models_seen)
    else:
        model_used = config.llm_model or config.llm_provider

    duration_seconds = time.perf_counter() - started
    summary_body = _build_summary_body(
        reviewed_files=reviewed_files,
        file_summaries=file_summaries,
        failed_files=failed_files,
        skipped_files=skipped_files,
        kept_findings=sorted_findings,
        overflow_findings=overflow_findings,
        max_inline_comments=max_inline_comments,
        model_used=model_used,
        duration_seconds=duration_seconds,
    )

    return PRReviewOutcome(
        summary_body=summary_body,
        comments=comments,
        findings=sorted_findings,
        overflow_findings=overflow_findings,
        reviewed_files=reviewed_files,
        failed_files=failed_files,
        skipped_files=skipped_files,
        model_used=model_used,
        duration_seconds=duration_seconds,
    )
