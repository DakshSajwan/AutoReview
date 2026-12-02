"""Tests for PR review orchestration, post-processing, formatting, and concurrency."""

from __future__ import annotations

import threading
import time

from autoreview.config import load_config
from autoreview.github_client import PRFile
from autoreview.llm.base import LLMClient, LLMError
from autoreview.llm.fake import FakeLLM
from autoreview.models import Category, Finding, ReviewResult, Severity
from autoreview.reviewer import MAX_INLINE_COMMENTS, review_pr_files


class _MappingLLM(LLMClient):
    def __init__(self, responses: dict[str, ReviewResult | Exception]) -> None:
        self._responses = responses

    def review_file(
        self,
        file_path: str,
        annotated_patch: str,
        language_hint: str | None = None,
    ) -> ReviewResult:
        self.last_validation_error = None
        self.last_model_used = "mapping-llm"
        outcome = self._responses[file_path]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_review_pr_files_marks_failed_llm_file_as_not_reviewed() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake"})
    files = [
        PRFile(
            filename="app/clean.py",
            status="modified",
            patch="@@ -1,1 +1,2 @@\n x = 1\n+y = 2",
            additions=1,
            deletions=0,
        ),
        PRFile(
            filename="app/broken.py",
            status="modified",
            patch="@@ -1,1 +1,2 @@\n a = 1\n+b = 2",
            additions=1,
            deletions=0,
        ),
    ]
    llm = _MappingLLM(
        {
            "app/clean.py": ReviewResult(summary="No issues.", findings=[]),
            "app/broken.py": LLMError("Gemini API failed with status 503"),
        }
    )

    outcome = review_pr_files(files, llm, cfg)

    assert outcome.reviewed_files == ["app/clean.py"]
    assert len(outcome.failed_files) == 1
    assert outcome.failed_files[0].filename == "app/broken.py"
    assert "not reviewed" in outcome.summary_body.lower()
    assert "`app/broken.py`: not reviewed" in outcome.summary_body
    assert "no issues found" not in outcome.summary_body.lower()


def test_review_pr_files_all_failed_never_says_no_issues_found() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake"})
    files = [
        PRFile(
            filename="app/db.py",
            status="modified",
            patch="@@ -1,1 +1,2 @@\n a = 1\n+b = 2",
            additions=1,
            deletions=0,
        )
    ]
    llm = _MappingLLM({"app/db.py": LLMError("503 overload")})

    outcome = review_pr_files(files, llm, cfg)

    assert outcome.reviewed_files == []
    assert len(outcome.failed_files) == 1
    assert "not reviewed" in outcome.summary_body.lower()
    assert "no issues found" not in outcome.summary_body.lower()


def test_review_pr_files_drops_invalid_lines_and_below_min_severity() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake", "MIN_SEVERITY_TO_POST": "minor"})
    files = [
        PRFile(
            filename="app/service.py",
            status="modified",
            patch="@@ -10,1 +10,2 @@\n x = 1\n+y = 2",
            additions=1,
            deletions=0,
        )
    ]
    llm = _MappingLLM(
        {
            "app/service.py": ReviewResult(
                summary="Found minor and info items.",
                findings=[
                    Finding(
                        file="app/service.py",
                        line=11,
                        severity=Severity.MAJOR,
                        category=Category.BUG,
                        title="Potential bug",
                        message="Fix y calculation.",
                        suggestion="y = x + 1",
                    ),
                    Finding(
                        file="app/service.py",
                        line=11,
                        severity=Severity.INFO,
                        category=Category.STYLE,
                        title="Nit style",
                        message="Optional polish.",
                    ),
                    Finding(
                        file="app/service.py",
                        line=99,
                        severity=Severity.CRITICAL,
                        category=Category.SECURITY,
                        title="Off-diff finding",
                        message="Line 99 is outside the diff hunk.",
                    ),
                ],
            )
        }
    )

    outcome = review_pr_files(files, llm, cfg)

    assert len(outcome.findings) == 1
    assert outcome.findings[0].title == "Potential bug"
    assert len(outcome.comments) == 1
    assert outcome.comments[0].line == 11
    assert outcome.comments[0].side == "RIGHT"
    assert "🟠" in outcome.comments[0].body
    assert "`bug`" in outcome.comments[0].body
    assert "<details>" in outcome.comments[0].body
    assert "y = x + 1" in outcome.comments[0].body
    assert "Off-diff finding" not in outcome.summary_body
    assert "Nit style" not in outcome.summary_body


def test_review_pr_files_deduplicates_and_sorts_findings() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake", "MIN_SEVERITY_TO_POST": "info"})
    files = [
        PRFile(
            filename="b_file.py",
            status="modified",
            patch="@@ -1,1 +1,3 @@\n a = 1\n+b = 2\n+c = 3",
            additions=2,
            deletions=0,
        ),
        PRFile(
            filename="a_file.py",
            status="modified",
            patch="@@ -1,1 +1,3 @@\n x = 1\n+y = eval(z)\n+w = 4",
            additions=2,
            deletions=0,
        ),
    ]
    llm = _MappingLLM(
        {
            "b_file.py": ReviewResult(
                summary="Issues in b_file.",
                findings=[
                    Finding(
                        file="b_file.py",
                        line=2,
                        severity=Severity.MINOR,
                        category=Category.READABILITY,
                        title="Unclear variable name",
                        message="Rename b to count.",
                    ),
                    Finding(
                        file="b_file.py",
                        line=2,
                        severity=Severity.MAJOR,
                        category=Category.READABILITY,
                        title="Unclear variable name!",
                        message="Rename b to something descriptive.",
                        suggestion="count = 2",
                    ),
                    Finding(
                        file="b_file.py",
                        line=3,
                        severity=Severity.CRITICAL,
                        category=Category.BUG,
                        title="Division by zero risk",
                        message="Denominator may be zero.",
                    ),
                ],
            ),
            "a_file.py": ReviewResult(
                summary="Issues in a_file.",
                findings=[
                    Finding(
                        file="a_file.py",
                        line=2,
                        severity=Severity.CRITICAL,
                        category=Category.SECURITY,
                        title="Avoid eval on untrusted input",
                        message="Use literal_eval.",
                    ),
                    Finding(
                        file="a_file.py",
                        line=2,
                        severity=Severity.INFO,
                        category=Category.STYLE,
                        title="Prefer trailing newline",
                        message="Add newline at EOF.",
                    ),
                ],
            ),
        }
    )

    outcome = review_pr_files(files, llm, cfg)

    # Duplicate on b_file.py line 2 collapsed into MAJOR; distinct findings kept.
    assert [(f.severity, f.file, f.line, f.title) for f in outcome.findings] == [
        (Severity.CRITICAL, "a_file.py", 2, "Avoid eval on untrusted input"),
        (Severity.CRITICAL, "b_file.py", 3, "Division by zero risk"),
        (Severity.MAJOR, "b_file.py", 2, "Unclear variable name!"),
        (Severity.INFO, "a_file.py", 2, "Prefer trailing newline"),
    ]
    expected_counts = "🔴 Critical: 2 | 🟠 Major: 1 | 🟡 Minor: 0 | 🔵 Info: 1"
    assert expected_counts in outcome.summary_body
    assert "mapping-llm" in outcome.summary_body


def test_review_pr_files_caps_inline_comments_at_30_and_puts_overflow_in_body() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake", "MIN_SEVERITY_TO_POST": "minor"})
    patch_lines = ["@@ -1,1 +1,36 @@", " header = True"]
    for idx in range(2, 37):
        patch_lines.append(f"+x_{idx} = {idx}  # TODO: cleanup item {idx}")

    files = [
        PRFile(
            filename="app/many.py",
            status="modified",
            patch="\n".join(patch_lines),
            additions=35,
            deletions=0,
        )
    ]

    outcome = review_pr_files(files, FakeLLM(), cfg)

    assert len(outcome.findings) == 35
    assert len(outcome.comments) == MAX_INLINE_COMMENTS == 30
    assert len(outcome.overflow_findings) == 5
    assert "inline comment limit of 30 reached" in outcome.summary_body
    assert "`app/many.py:32`" in outcome.summary_body
    assert "`app/many.py:36`" in outcome.summary_body


def test_review_pr_files_caps_max_files_and_lists_skipped_in_summary() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake", "MAX_FILES_PER_REVIEW": "1"})
    files = [
        PRFile(
            filename="app/first.py",
            status="modified",
            patch="@@ -1,1 +1,2 @@\n x = 1\n+y = 2",
            additions=1,
            deletions=0,
        ),
        PRFile(
            filename="app/second.py",
            status="modified",
            patch="@@ -1,1 +1,2 @@\n a = 1\n+b = 2",
            additions=1,
            deletions=0,
        ),
    ]

    outcome = review_pr_files(files, FakeLLM(), cfg)

    assert outcome.reviewed_files == ["app/first.py"]
    assert len(outcome.skipped_files) == 1
    assert outcome.skipped_files[0].filename == "app/second.py"
    assert "MAX_FILES_PER_REVIEW" in outcome.skipped_files[0].reason
    assert "### Skipped files" in outcome.summary_body
    assert "`app/second.py`: exceeded MAX_FILES_PER_REVIEW" in outcome.summary_body


def test_review_pr_files_limits_concurrency() -> None:
    cfg = load_config({"LLM_PROVIDER": "fake"})
    files = [
        PRFile(
            filename=f"app/f{idx}.py",
            status="modified",
            patch="@@ -1,1 +1,2 @@\n x = 1\n+y = 2",
            additions=1,
            deletions=0,
        )
        for idx in range(6)
    ]

    lock = threading.Lock()
    active = 0
    peak_active = 0

    class _SlowLLM(LLMClient):
        def review_file(
            self,
            file_path: str,
            annotated_patch: str,
            language_hint: str | None = None,
        ) -> ReviewResult:
            nonlocal active, peak_active
            with lock:
                active += 1
                peak_active = max(peak_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            self.last_validation_error = None
            self.last_model_used = "slow-llm"
            return ReviewResult(summary=f"Clean {file_path}", findings=[])

    outcome = review_pr_files(files, _SlowLLM(), cfg, max_concurrency=2)

    assert len(outcome.reviewed_files) == 6
    assert 1 <= peak_active <= 2
    assert "No issues found" in outcome.summary_body
