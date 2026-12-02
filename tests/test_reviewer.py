"""Tests for pull request review orchestration and failed-file handling."""

from __future__ import annotations

from autoreview.config import load_config
from autoreview.github_client import PRFile
from autoreview.llm.base import LLMClient, LLMError
from autoreview.models import Category, Finding, ReviewResult, Severity
from autoreview.reviewer import review_pr_files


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


def test_review_pr_files_filters_severity_and_maps_inline_vs_off_diff() -> None:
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
                        message="Should still appear in body.",
                    ),
                ],
            )
        }
    )

    outcome = review_pr_files(files, llm, cfg)

    assert len(outcome.findings) == 2  # info filtered out
    assert len(outcome.comments) == 1
    assert outcome.comments[0].line == 11
    assert outcome.comments[0].side == "RIGHT"
    assert "Off-diff finding" in outcome.summary_body
