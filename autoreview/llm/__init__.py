"""LLM provider clients and abstractions."""

from autoreview.llm.base import (
    LLMAuthError,
    LLMClient,
    LLMError,
    LLMInvalidResponseError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMTimeoutError,
    parse_with_repair,
    strip_markdown_fences,
    validate_review_json,
)
from autoreview.llm.factory import create_llm_client
from autoreview.llm.fake import FakeLLM
from autoreview.llm.gemini import GeminiLLM

__all__ = [
    "FakeLLM",
    "GeminiLLM",
    "LLMAuthError",
    "LLMClient",
    "LLMError",
    "LLMInvalidResponseError",
    "LLMModelNotFoundError",
    "LLMRateLimitError",
    "LLMTimeoutError",
    "create_llm_client",
    "parse_with_repair",
    "strip_markdown_fences",
    "validate_review_json",
]
