"""Abstract LLM client interface and shared JSON validation/repair helpers."""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Callable

from pydantic import ValidationError

from autoreview.models import ReviewResult
from autoreview.prompts import build_repair_prompt

logger = logging.getLogger(__name__)

_OPEN_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\r?\n?", re.IGNORECASE)
_CLOSE_FENCE_RE = re.compile(r"\r?\n?\s*```\s*$")


class LLMError(RuntimeError):
    """Base error raised when an LLM provider call fails."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMAuthError(LLMError):
    """Raised when the provider rejects authentication or API key credentials."""


class LLMModelNotFoundError(LLMError):
    """Raised when the configured model name is unknown or unsupported."""


class LLMTimeoutError(LLMError):
    """Raised when an LLM request times out after bounded retries."""


class LLMRateLimitError(LLMError):
    """Raised when an LLM request is rate-limited after bounded retries."""


class LLMInvalidResponseError(LLMError):
    """Raised when the model returns invalid JSON that fails repair."""


def strip_markdown_fences(raw_text: str) -> str:
    """Remove wrapping markdown code fences (e.g. ```json ... ```) if present."""
    stripped = raw_text.strip()
    if stripped.startswith("```"):
        stripped = _OPEN_FENCE_RE.sub("", stripped, count=1)
        stripped = _CLOSE_FENCE_RE.sub("", stripped, count=1)
    return stripped.strip()


def validate_review_json(raw_text: str) -> ReviewResult:
    """Strip optional markdown fences and validate JSON against ReviewResult."""
    cleaned = strip_markdown_fences(raw_text)
    return ReviewResult.model_validate_json(cleaned)


def parse_with_repair(
    raw_text: str,
    file_path: str,
    repair_fn: Callable[[str], str],
) -> tuple[ReviewResult, str | None, str | None]:
    """Validate model output, retrying once with a repair prompt on invalid JSON.

    Returns (result, final_raw_text, validation_error_or_none). If both the
    initial output and repaired output fail validation, logs a warning and
    returns an empty ReviewResult alongside the validation error description.
    """
    try:
        return validate_review_json(raw_text), raw_text, None
    except ValidationError as first_error:
        logger.info(
            "Initial LLM output invalid for %s; attempting one repair retry",
            file_path,
        )
        repair_prompt = build_repair_prompt(file_path, raw_text, str(first_error))
        repaired_text = repair_fn(repair_prompt)

        try:
            return validate_review_json(repaired_text), repaired_text, None
        except ValidationError as second_error:
            logger.warning(
                "LLM output remained invalid after repair for %s: %s",
                file_path,
                second_error,
            )
            return (
                ReviewResult(summary="", findings=[]),
                repaired_text,
                str(second_error),
            )


class LLMClient(ABC):
    """Abstract interface for per-file pull request code review LLM clients."""

    last_raw_response: str | None = None
    last_validation_error: str | None = None
    last_model_used: str | None = None

    @abstractmethod
    def review_file(
        self,
        file_path: str,
        annotated_patch: str,
        language_hint: str | None = None,
    ) -> ReviewResult:
        """Review a single file diff and return structured findings."""
