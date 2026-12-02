"""Gemini LLM provider using the official google-genai Interactions API."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai._gaos.errors.genaierror import GenAiError

from autoreview.llm.base import (
    LLMAuthError,
    LLMClient,
    LLMError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMTimeoutError,
    parse_with_repair,
)
from autoreview.models import ReviewResult
from autoreview.prompts import SYSTEM_PROMPT, build_review_prompt

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "gemini-4-hydrogen"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_RESPONSE_SCHEMA = ReviewResult.model_json_schema()


def _default_jitter(delay: float) -> float:
    """Return uniform positive jitter up to 50% of the exponential backoff delay."""
    return random.uniform(0.0, delay * 0.5)


def _parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
    if not headers:
        return None
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


def _extract_status_code(exc: Exception) -> int | None:
    if isinstance(exc, GenAiError):
        return exc.status_code
    if isinstance(exc, genai_errors.APIError):
        return exc.code
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    return None


def _extract_error_text(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, str) and body.strip():
        return f"{exc} {body}".lower()
    return str(exc).lower()


def _is_rate_limit_error(exc: Exception, status_code: int | None) -> bool:
    if status_code == 429:
        return True
    msg = _extract_error_text(exc)
    return "rate limit" in msg or "resource_exhausted" in msg or "quota" in msg


def _is_auth_error(exc: Exception, status_code: int | None) -> bool:
    msg = _extract_error_text(exc)
    if "api key" in msg or "api_key_invalid" in msg or "unauthenticated" in msg:
        return True
    return status_code in (401, 403) and "model" not in msg


def _is_model_not_found_error(exc: Exception, status_code: int | None) -> bool:
    msg = _extract_error_text(exc)
    if status_code == 404:
        return True
    return "model" in msg and (
        "not found" in msg
        or "is not supported" in msg
        or "does not exist" in msg
        or "unknown model" in msg
    )


def _is_retryable_server_error(status_code: int | None) -> bool:
    return status_code is not None and 500 <= status_code < 600


def _is_timeout_exception(exc: Exception) -> bool:
    return isinstance(
        exc, (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException)
    )


class GeminiLLM(LLMClient):
    """LLMClient backed by the Gemini Interactions API with structured output."""

    def __init__(
        self,
        api_key: str,
        model: str = _DEFAULT_MODEL,
        *,
        fallback_model: str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[float], float] | None = None,
        client: Any | None = None,
    ) -> None:
        if client is None and (not api_key or not api_key.strip()):
            raise ValueError("Gemini API key must be a non-empty string")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")

        self._model = model or _DEFAULT_MODEL
        cleaned_fallback = (
            fallback_model.strip()
            if fallback_model is not None and fallback_model.strip()
            else None
        )
        self._fallback_model = (
            cleaned_fallback if cleaned_fallback != self._model else None
        )
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._sleep = sleep_fn
        self._jitter = _default_jitter if jitter_fn is None else jitter_fn
        # Keep per-call diagnostic fields thread-local so concurrent reviews stay safe.
        self._thread_state = threading.local()
        self.last_raw_response = None
        self.last_validation_error = None
        self.last_model_used = None
        self._client = (
            client
            if client is not None
            else genai.Client(
                api_key=api_key,
                http_options={
                    # HttpOptions.timeout is in milliseconds; disable SDK-internal
                    # retries so GeminiLLM's bounded retry loop controls backoff.
                    "timeout": int(timeout * 1000),
                    "retry_options": {"attempts": 1},
                },
            )
        )

    @property
    def last_raw_response(self) -> str | None:
        return getattr(self._thread_state, "last_raw_response", None)

    @last_raw_response.setter
    def last_raw_response(self, value: str | None) -> None:
        self._thread_state.last_raw_response = value

    @property
    def last_validation_error(self) -> str | None:
        return getattr(self._thread_state, "last_validation_error", None)

    @last_validation_error.setter
    def last_validation_error(self, value: str | None) -> None:
        self._thread_state.last_validation_error = value

    @property
    def last_model_used(self) -> str | None:
        return getattr(self._thread_state, "last_model_used", None)

    @last_model_used.setter
    def last_model_used(self, value: str | None) -> None:
        self._thread_state.last_model_used = value

    def _create_interaction(self, prompt: str, *, model: str) -> str:
        interaction = self._client.interactions.create(
            model=model,
            system_instruction=SYSTEM_PROMPT,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": _RESPONSE_SCHEMA,
            },
            store=False,
            timeout=self._timeout,
        )
        output_text = getattr(interaction, "output_text", None)
        return output_text if isinstance(output_text, str) else ""

    def _classify_exception(self, exc: Exception, *, model: str) -> LLMError:
        if _is_timeout_exception(exc):
            return LLMTimeoutError(f"Gemini request to '{model}' timed out")

        status_code = _extract_status_code(exc)
        if _is_rate_limit_error(exc, status_code):
            return LLMRateLimitError(
                f"Gemini API rate limit exceeded on '{model}' (status={status_code})",
                status_code=status_code,
            )
        if _is_auth_error(exc, status_code):
            return LLMAuthError(
                f"Gemini authentication failed (status={status_code}): "
                "check LLM_API_KEY",
                status_code=status_code,
            )
        if _is_model_not_found_error(exc, status_code):
            return LLMModelNotFoundError(
                f"Gemini model '{model}' was rejected "
                f"(status={status_code}): check LLM_MODEL",
                status_code=status_code,
            )
        if _is_retryable_server_error(status_code):
            return LLMError(
                f"Gemini API failed on '{model}' with status {status_code}",
                status_code=status_code,
            )
        return LLMError(
            f"Gemini API call failed on '{model}' (status={status_code}): "
            f"{type(exc).__name__}",
            status_code=status_code,
        )

    def _call_primary_with_retries(self, prompt: str) -> str:
        total_attempts = self._max_retries + 1
        for attempt in range(total_attempts):
            try:
                return self._create_interaction(prompt, model=self._model)
            except Exception as exc:
                is_timeout = _is_timeout_exception(exc)
                status_code = None if is_timeout else _extract_status_code(exc)
                rate_limited = not is_timeout and _is_rate_limit_error(exc, status_code)
                server_error = not is_timeout and _is_retryable_server_error(
                    status_code
                )

                if not (is_timeout or rate_limited or server_error):
                    raise self._classify_exception(exc, model=self._model) from exc

                if attempt >= self._max_retries:
                    classified = self._classify_exception(exc, model=self._model)
                    raise classified from exc

                headers = None if is_timeout else getattr(exc, "headers", None)
                retry_after = _parse_retry_after(headers) if rate_limited else None
                if retry_after is not None:
                    delay = retry_after
                else:
                    base_delay = self._backoff_base * (2**attempt)
                    delay = base_delay + max(0.0, self._jitter(base_delay))

                reason = "timeout" if is_timeout else f"status={status_code}"
                logger.warning(
                    "Gemini primary model '%s' failed (%s) on attempt %d/%d; "
                    "retrying in %.2fs",
                    self._model,
                    reason,
                    attempt + 1,
                    total_attempts,
                    delay,
                )
                self._sleep(delay)

        raise LLMError("Gemini request exhausted retries")

    def _call_single_attempt(self, prompt: str, *, model: str) -> str:
        try:
            return self._create_interaction(prompt, model=model)
        except Exception as exc:
            raise self._classify_exception(exc, model=model) from exc

    def _call_with_fallback(self, prompt: str) -> tuple[str, str]:
        try:
            return self._call_primary_with_retries(prompt), self._model
        except LLMError as primary_exc:
            # Only fall back on overload/transient failures (503/5xx, 429, timeout).
            is_overload_or_timeout = isinstance(
                primary_exc, (LLMTimeoutError, LLMRateLimitError)
            ) or _is_retryable_server_error(primary_exc.status_code)

            if not is_overload_or_timeout or self._fallback_model is None:
                raise

            logger.warning(
                "Primary model '%s' exhausted retries (%s); trying fallback model '%s'",
                self._model,
                primary_exc,
                self._fallback_model,
            )
            try:
                text = self._call_single_attempt(prompt, model=self._fallback_model)
                return text, self._fallback_model
            except LLMError as fallback_exc:
                combined_msg = (
                    f"Primary model '{self._model}' failed ({primary_exc}) and "
                    f"fallback model '{self._fallback_model}' failed ({fallback_exc})"
                )
                if isinstance(fallback_exc, LLMTimeoutError):
                    raise LLMTimeoutError(
                        combined_msg, status_code=fallback_exc.status_code
                    ) from fallback_exc
                if isinstance(fallback_exc, LLMRateLimitError):
                    raise LLMRateLimitError(
                        combined_msg, status_code=fallback_exc.status_code
                    ) from fallback_exc
                raise LLMError(
                    combined_msg, status_code=fallback_exc.status_code
                ) from fallback_exc

    def review_file(
        self,
        file_path: str,
        annotated_patch: str,
        language_hint: str | None = None,
    ) -> ReviewResult:
        """Review one file diff via Gemini with primary retries and fallback."""
        self.last_raw_response = None
        self.last_validation_error = None
        self.last_model_used = None

        prompt = build_review_prompt(file_path, annotated_patch, language_hint)
        raw_text, used_model = self._call_with_fallback(prompt)

        def _repair(repair_prompt: str) -> str:
            return self._call_single_attempt(repair_prompt, model=used_model)

        result, final_raw, validation_error = parse_with_repair(
            raw_text,
            file_path,
            _repair,
        )
        self.last_raw_response = final_raw
        self.last_validation_error = validation_error
        self.last_model_used = used_model
        logger.info("Review for %s produced by model '%s'", file_path, used_model)
        return result
