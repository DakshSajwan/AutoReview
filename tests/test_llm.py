"""Tests for LLM clients, JSON fence/repair robustness, retries, and factory."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import httpx2
import pytest
from google.genai._gaos.errors.genaierror import GenAiError

from autoreview.config import load_config
from autoreview.llm import (
    FakeLLM,
    GeminiLLM,
    LLMRateLimitError,
    LLMTimeoutError,
    create_llm_client,
    strip_markdown_fences,
)
from autoreview.models import Category, Finding, ReviewResult, Severity


def _valid_review_json(line: int = 12) -> str:
    payload = {
        "summary": "Found one bug.",
        "findings": [
            {
                "file": "src/app.py",
                "line": line,
                "severity": "major",
                "category": "bug",
                "title": "Possible null dereference",
                "message": "Check for None before indexing.",
                "suggestion": "if item is None: return",
            }
        ],
    }
    return json.dumps(payload)


def _mock_genai_client(responses: list[object]) -> MagicMock:
    client = MagicMock()
    side_effects: list[object] = []
    for item in responses:
        if isinstance(item, Exception):
            side_effects.append(item)
        else:
            side_effects.append(SimpleNamespace(output_text=item))
    client.interactions.create.side_effect = side_effects
    return client


def test_fake_llm_is_deterministic_and_cites_annotated_line() -> None:
    patch = (
        "@@ -10,2 +10,3 @@\n"
        "  10  def run(user_expr: str):\n"
        "  11 +    # TODO: tighten validation\n"
        "  12 +    return eval(user_expr)"
    )
    llm = FakeLLM()

    first = llm.review_file("src/runner.py", patch, "python")
    second = llm.review_file("src/runner.py", patch, "python")

    assert first == second
    assert len(first.findings) == 2
    assert first.findings[0].line == 11
    assert first.findings[0].severity is Severity.MINOR
    assert first.findings[1].line == 12
    assert first.findings[1].severity is Severity.CRITICAL
    assert first.findings[1].category is Category.SECURITY


def test_fake_llm_clean_patch_returns_empty_findings() -> None:
    patch = "@@ -1,1 +1,2 @@\n   1  x = 1\n   2 +y = 2"
    result = FakeLLM().review_file("src/clean.py", patch, "python")

    assert result.findings == []
    assert "no issues" in result.summary.lower()


def test_fake_llm_supports_canned_result() -> None:
    canned = ReviewResult(
        summary="Canned",
        findings=[
            Finding(
                file="a.py",
                line=3,
                severity=Severity.INFO,
                category=Category.READABILITY,
                title="Rename helper",
                message="Clarify intent.",
            )
        ],
    )
    assert FakeLLM(canned_result=canned).review_file("a.py", "", None) == canned


def test_factory_selects_configured_provider() -> None:
    fake_cfg = load_config({"LLM_PROVIDER": "fake"})
    assert isinstance(create_llm_client(fake_cfg), FakeLLM)

    gemini_cfg = load_config(
        {
            "GITHUB_TOKEN": "tok",
            "GITHUB_WEBHOOK_SECRET": "sec",
            "LLM_PROVIDER": "gemini",
            "LLM_API_KEY": "gem-key",
            "LLM_MODEL": "gemini-4-hydrogen",
        }
    )
    gemini_client = create_llm_client(gemini_cfg)
    assert isinstance(gemini_client, GeminiLLM)
    assert gemini_client._model == "gemini-4-hydrogen"

    anthropic_cfg = load_config(
        {
            "GITHUB_TOKEN": "tok",
            "GITHUB_WEBHOOK_SECRET": "sec",
            "LLM_PROVIDER": "anthropic",
            "LLM_API_KEY": "ant-key",
            "LLM_MODEL": "claude-sonnet-4-5",
        }
    )
    with pytest.raises(NotImplementedError):
        create_llm_client(anthropic_cfg)


def test_strip_markdown_fences_handles_json_and_plain_fences() -> None:
    assert strip_markdown_fences('```json\n{"summary":"ok","findings":[]}\n```') == (
        '{"summary":"ok","findings":[]}'
    )
    assert strip_markdown_fences('```\n{"summary":"ok","findings":[]}\n```') == (
        '{"summary":"ok","findings":[]}'
    )


def test_gemini_llm_parses_fenced_json_and_sends_schema() -> None:
    fenced = f"```json\n{_valid_review_json(15)}\n```"
    sdk_client = _mock_genai_client([fenced])

    llm = GeminiLLM(
        api_key="test-key",
        model="gemini-4-hydrogen",
        timeout=25.0,
        client=sdk_client,
    )
    result = llm.review_file("src/app.py", "  15 +x = y[0]", "python")

    assert result.summary == "Found one bug."
    assert len(result.findings) == 1
    assert result.findings[0].line == 15

    kwargs = sdk_client.interactions.create.call_args.kwargs
    assert kwargs["model"] == "gemini-4-hydrogen"
    assert kwargs["store"] is False
    assert kwargs["timeout"] == 25.0
    assert kwargs["response_format"]["mime_type"] == "application/json"
    assert kwargs["response_format"]["type"] == "text"
    assert "properties" in kwargs["response_format"]["schema"]
    assert "<UNTRUSTED_DIFF" in kwargs["input"]


def test_gemini_llm_repairs_invalid_json_once() -> None:
    sdk_client = _mock_genai_client(
        [
            "{not valid json",
            _valid_review_json(22),
        ]
    )
    llm = GeminiLLM(api_key="test-key", client=sdk_client)

    result = llm.review_file("src/app.py", "  22 +bad()", "python")

    assert sdk_client.interactions.create.call_count == 2
    assert len(result.findings) == 1
    assert result.findings[0].line == 22
    repair_call_input = sdk_client.interactions.create.call_args_list[1].kwargs["input"]
    assert "<INVALID_JSON>" in repair_call_input


def test_gemini_llm_repairs_schema_violation_once() -> None:
    bad_schema_json = json.dumps(
        {
            "summary": "Invalid finding line.",
            "findings": [
                {
                    "file": "src/app.py",
                    "line": 0,  # violates line >= 1
                    "severity": "major",
                    "category": "bug",
                    "title": "Bad line",
                    "message": "Line must be >= 1.",
                }
            ],
        }
    )
    sdk_client = _mock_genai_client([bad_schema_json, _valid_review_json(9)])
    llm = GeminiLLM(api_key="test-key", client=sdk_client)

    result = llm.review_file("src/app.py", "   9 +x = 1", "python")

    assert sdk_client.interactions.create.call_count == 2
    assert result.findings[0].line == 9


def test_gemini_llm_returns_empty_result_after_failed_repair(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad_title = json.dumps(
        {
            "summary": "Still broken",
            "findings": [
                {
                    "file": "src/app.py",
                    "line": 1,
                    "severity": "major",
                    "category": "bug",
                    "title": "t" * 81,  # violates max_length=80
                    "message": "Title too long.",
                }
            ],
        }
    )
    sdk_client = _mock_genai_client(["not json", bad_title])
    llm = GeminiLLM(api_key="test-key", client=sdk_client)

    with caplog.at_level(logging.WARNING):
        result = llm.review_file("src/app.py", "   1 +x = 1", "python")

    assert sdk_client.interactions.create.call_count == 2
    assert result == ReviewResult(summary="", findings=[])
    assert "remained invalid after repair" in caplog.text


def test_gemini_llm_retries_timeout_with_backoff_then_raises() -> None:
    sleeps: list[float] = []
    sdk_client = _mock_genai_client(
        [
            httpx2.ReadTimeout("timed out"),
            TimeoutError("timed out"),
            httpx.ReadTimeout("timed out"),
        ]
    )
    llm = GeminiLLM(
        api_key="secret-gem-key",
        max_retries=2,
        backoff_base=0.5,
        sleep_fn=sleeps.append,
        jitter_fn=lambda _d: 0.0,
        client=sdk_client,
    )

    with pytest.raises(LLMTimeoutError) as exc_info:
        llm.review_file("src/app.py", "   1 +x = 1", "python")

    assert sleeps == [0.5, 1.0]
    assert sdk_client.interactions.create.call_count == 3
    assert "secret-gem-key" not in str(exc_info.value)


def test_gemini_llm_retries_rate_limit_and_respects_retry_after() -> None:
    sleeps: list[float] = []
    raw_429 = httpx.Response(429, headers={"Retry-After": "4"}, text="rate limited")
    rate_err = GenAiError("429 Too Many Requests", raw_429)
    sdk_client = _mock_genai_client([rate_err, _valid_review_json(5)])

    llm = GeminiLLM(
        api_key="test-key",
        max_retries=2,
        backoff_base=1.0,
        sleep_fn=sleeps.append,
        client=sdk_client,
    )
    result = llm.review_file("src/app.py", "   5 +x = 1", "python")

    assert sleeps == [4.0]
    assert len(result.findings) == 1
    assert result.findings[0].line == 5


def test_gemini_llm_rate_limit_exhausted_raises() -> None:
    sleeps: list[float] = []
    raw_429 = httpx.Response(429, text="rate limited")
    rate_err = GenAiError("429 Too Many Requests", raw_429)
    sdk_client = _mock_genai_client([rate_err, rate_err])

    llm = GeminiLLM(
        api_key="test-key",
        max_retries=1,
        backoff_base=1.0,
        sleep_fn=sleeps.append,
        jitter_fn=lambda _d: 0.0,
        client=sdk_client,
    )
    with pytest.raises(LLMRateLimitError):
        llm.review_file("src/app.py", "   5 +x = 1", "python")

    assert sleeps == [1.0]


def test_gemini_llm_primary_succeeds_and_logs_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sdk_client = _mock_genai_client([_valid_review_json(8)])
    llm = GeminiLLM(
        api_key="test-key",
        model="gemini-4-hydrogen",
        fallback_model="gemini-3.5-flash-lite",
        client=sdk_client,
    )

    with caplog.at_level(logging.INFO):
        result = llm.review_file("src/app.py", "   8 +x = 1", "python")

    assert len(result.findings) == 1
    assert result.findings[0].line == 8
    assert llm.last_model_used == "gemini-4-hydrogen"
    assert sdk_client.interactions.create.call_count == 1
    assert sdk_client.interactions.create.call_args.kwargs["model"] == (
        "gemini-4-hydrogen"
    )
    assert "gemini-4-hydrogen" in caplog.text


def test_gemini_llm_primary_503_four_attempts_then_fallback_succeeds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sleeps: list[float] = []
    raw_503 = httpx.Response(503, text="Service Unavailable")
    err_503 = GenAiError("503 Service Unavailable", raw_503)
    sdk_client = _mock_genai_client(
        [
            err_503,
            err_503,
            err_503,
            err_503,
            _valid_review_json(14),
        ]
    )

    llm = GeminiLLM(
        api_key="test-key",
        model="gemini-4-hydrogen",
        fallback_model="gemini-3.5-flash-lite",
        backoff_base=1.0,
        sleep_fn=sleeps.append,
        client=sdk_client,
    )

    with caplog.at_level(logging.INFO):
        result = llm.review_file("src/app.py", "  14 +x = 1", "python")

    assert len(result.findings) == 1
    assert result.findings[0].line == 14
    assert llm.last_model_used == "gemini-3.5-flash-lite"
    # 4 attempts on primary (3 sleeps with backoff + jitter), then 1 fallback attempt.
    assert len(sleeps) == 3
    assert 1.0 <= sleeps[0] <= 1.5
    assert 2.0 <= sleeps[1] <= 3.0
    assert 4.0 <= sleeps[2] <= 6.0

    called_models = [
        call.kwargs["model"] for call in sdk_client.interactions.create.call_args_list
    ]
    assert called_models == [
        "gemini-4-hydrogen",
        "gemini-4-hydrogen",
        "gemini-4-hydrogen",
        "gemini-4-hydrogen",
        "gemini-3.5-flash-lite",
    ]
    assert "gemini-3.5-flash-lite" in caplog.text


def test_gemini_llm_primary_and_fallback_both_fail_raises_clear_error() -> None:
    sleeps: list[float] = []
    raw_503 = httpx.Response(503, text="Service Unavailable")
    err_503 = GenAiError("503 Service Unavailable", raw_503)
    sdk_client = _mock_genai_client([err_503, err_503, err_503, err_503, err_503])

    llm = GeminiLLM(
        api_key="test-key",
        model="gemini-4-hydrogen",
        fallback_model="gemini-3.5-flash-lite",
        backoff_base=0.5,
        sleep_fn=sleeps.append,
        jitter_fn=lambda _d: 0.0,
        client=sdk_client,
    )

    with pytest.raises(Exception) as exc_info:
        llm.review_file("src/app.py", "  14 +x = 1", "python")

    msg = str(exc_info.value)
    assert "gemini-4-hydrogen" in msg
    assert "gemini-3.5-flash-lite" in msg
    assert sdk_client.interactions.create.call_count == 5
    assert sleeps == [0.5, 1.0, 2.0]


def test_factory_passes_fallback_model_when_configured() -> None:
    cfg = load_config(
        {
            "GITHUB_TOKEN": "tok",
            "GITHUB_WEBHOOK_SECRET": "sec",
            "LLM_PROVIDER": "gemini",
            "LLM_API_KEY": "gem-key",
            "LLM_MODEL": "gemini-4-hydrogen",
            "LLM_FALLBACK_MODEL": "gemini-3.5-flash-lite",
        }
    )
    client = create_llm_client(cfg)
    assert isinstance(client, GeminiLLM)
    assert client._fallback_model == "gemini-3.5-flash-lite"

    cfg_no_fallback = load_config(
        {
            "GITHUB_TOKEN": "tok",
            "GITHUB_WEBHOOK_SECRET": "sec",
            "LLM_PROVIDER": "gemini",
            "LLM_API_KEY": "gem-key",
            "LLM_MODEL": "gemini-4-hydrogen",
        }
    )
    client_no_fallback = create_llm_client(cfg_no_fallback)
    assert isinstance(client_no_fallback, GeminiLLM)
    assert client_no_fallback._fallback_model is None
