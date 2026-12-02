"""Tests for Pydantic v2 review domain models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from autoreview.models import Category, Finding, ReviewResult, Severity


def test_review_result_validates_complete_payload() -> None:
    result = ReviewResult(
        summary="Found one potential security issue.",
        findings=[
            Finding(
                file="autoreview/app.py",
                line=12,
                severity=Severity.CRITICAL,
                category=Category.SECURITY,
                title="Avoid unsanitized shell invocation",
                message="User input reaches subprocess with shell=True.",
                suggestion="Pass argument list with shell=False.",
            )
        ],
    )

    assert result.summary == "Found one potential security issue."
    assert len(result.findings) == 1
    assert result.findings[0].severity is Severity.CRITICAL
    assert result.findings[0].category is Category.SECURITY


def test_finding_rejects_line_less_than_one() -> None:
    with pytest.raises(ValidationError):
        Finding(
            file="app.py",
            line=0,
            severity=Severity.MINOR,
            category=Category.STYLE,
            title="Zero line",
            message="Line numbers must be 1-based.",
        )


def test_finding_rejects_bool_as_line() -> None:
    with pytest.raises(ValidationError):
        Finding(
            file="app.py",
            line=True,  # type: ignore[arg-type]
            severity=Severity.MINOR,
            category=Category.STYLE,
            title="Bool line",
            message="Boolean must not coerce to int line.",
        )


def test_finding_rejects_title_over_80_chars() -> None:
    with pytest.raises(ValidationError):
        Finding(
            file="app.py",
            line=5,
            severity=Severity.MAJOR,
            category=Category.BUG,
            title="x" * 81,
            message="Title exceeds max length.",
        )


@pytest.mark.parametrize("bad_severity", ["blocker", "high", ""])
def test_finding_rejects_invalid_severity(bad_severity: str) -> None:
    with pytest.raises(ValidationError):
        Finding(
            file="app.py",
            line=5,
            severity=bad_severity,  # type: ignore[arg-type]
            category=Category.BUG,
            title="Bad severity",
            message="Invalid severity value.",
        )


@pytest.mark.parametrize("bad_category", ["unknown", "lint", ""])
def test_finding_rejects_invalid_category(bad_category: str) -> None:
    with pytest.raises(ValidationError):
        Finding(
            file="app.py",
            line=5,
            severity=Severity.INFO,
            category=bad_category,  # type: ignore[arg-type]
            title="Bad category",
            message="Invalid category value.",
        )
