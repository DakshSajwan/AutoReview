"""Domain schemas for pull request code reviews."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field, StrictInt, StrictStr


class Severity(StrEnum):
    """Severity levels for code review findings."""

    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    INFO = "info"


class Category(StrEnum):
    """Classification categories for code review findings."""

    BUG = "bug"
    SECURITY = "security"
    PERFORMANCE = "performance"
    MAINTAINABILITY = "maintainability"
    READABILITY = "readability"
    ERROR_HANDLING = "error_handling"
    TESTING = "testing"
    DOCUMENTATION = "documentation"
    STYLE = "style"


class Finding(BaseModel):
    """Single actionable issue identified on a changed line in a PR diff."""

    file: StrictStr = Field(min_length=1)
    line: StrictInt = Field(ge=1)
    severity: Severity
    category: Category
    title: StrictStr = Field(min_length=1, max_length=80)
    message: StrictStr = Field(min_length=1)
    suggestion: StrictStr | None = None


class ReviewResult(BaseModel):
    """Structured review output returned by an LLM provider for one file."""

    summary: StrictStr
    findings: list[Finding] = Field(default_factory=list)
