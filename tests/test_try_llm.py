"""Tests for scripts/try_llm.py formatting, dotenv loading, and error diagnostics."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from google.genai._gaos.errors.genaierror import GenAiError

from autoreview.config import load_config
from autoreview.llm import (
    GeminiLLM,
    LLMAuthError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from autoreview.models import Category, Finding, ReviewResult, Severity
from scripts.try_llm import (
    classify_error,
    format_findings_table,
    load_real_provider_config,
    parse_dotenv,
    run_try_llm,
)


def test_parse_dotenv_handles_comments_quotes_and_export(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "LLM_PROVIDER=gemini\n"
        'export LLM_API_KEY="secret-key"\n'
        "LLM_MODEL='gemini-4-hydrogen'\n",
        encoding="utf-8",
    )

    assert parse_dotenv(env_file) == {
        "LLM_PROVIDER": "gemini",
        "LLM_API_KEY": "secret-key",
        "LLM_MODEL": "gemini-4-hydrogen",
    }


def test_load_real_provider_config_rejects_fake_provider(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("LLM_PROVIDER=fake\n", encoding="utf-8")

    with pytest.raises(Exception, match="fake"):
        load_real_provider_config(env_file, environ={})


def test_format_findings_table_renders_columns() -> None:
    table = format_findings_table(
        [
            Finding(
                file="app/db.py",
                line=10,
                severity=Severity.CRITICAL,
                category=Category.SECURITY,
                title="SQL injection via f-string",
                message="Use parameterized queries.",
            )
        ]
    )
    assert "Line" in table
    assert "Severity" in table
    assert "10" in table
    assert "critical" in table
    assert "security" in table
    assert "SQL injection via f-string" in table


@pytest.mark.parametrize(
    ("exc", "expected_label"),
    [
        (LLMAuthError("bad key", status_code=401), "Invalid API Key"),
        (LLMModelNotFoundError("no model", status_code=404), "Wrong Model Name"),
        (LLMRateLimitError("slow down", status_code=429), "Rate Limit"),
        (LLMTimeoutError("timed out"), "Timeout"),
    ],
)
def test_classify_error_distinguishes_failure_modes(
    exc: Exception,
    expected_label: str,
) -> None:
    label, _ = classify_error(exc)
    assert label == expected_label


def test_gemini_llm_raises_auth_and_model_errors() -> None:
    auth_client = MagicMock()
    auth_resp = httpx.Response(400, text='{"error": "API_KEY_INVALID"}')
    auth_client.interactions.create.side_effect = GenAiError(
        "API key not valid", auth_resp
    )
    llm_auth = GeminiLLM(api_key="bad-key", client=auth_client)
    with pytest.raises(LLMAuthError):
        llm_auth.review_file("app/db.py", "   1 +x=1", "python")

    model_client = MagicMock()
    model_resp = httpx.Response(404, text='{"error": "Model not found"}')
    model_client.interactions.create.side_effect = GenAiError(
        "models/unknown is not found", model_resp
    )
    llm_model = GeminiLLM(api_key="ok-key", model="models/unknown", client=model_client)
    with pytest.raises(LLMModelNotFoundError):
        llm_model.review_file("app/db.py", "   1 +x=1", "python")


def test_run_try_llm_prints_table_raw_output_and_never_api_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = load_config(
        {
            "GITHUB_TOKEN": "gh-tok",
            "GITHUB_WEBHOOK_SECRET": "gh-sec",
            "LLM_PROVIDER": "gemini",
            "LLM_API_KEY": "super-secret-api-key-123",
            "LLM_MODEL": "gemini-4-hydrogen",
        }
    )

    mock_client = MagicMock()
    mock_client.review_file.return_value = ReviewResult(
        summary="Critical issues found in app/db.py.",
        findings=[
            Finding(
                file="app/db.py",
                line=4,
                severity=Severity.CRITICAL,
                category=Category.SECURITY,
                title="Hardcoded database password",
                message="Move DB_PASSWORD to environment variables.",
            )
        ],
    )
    mock_client.last_raw_response = '{"summary":"ok","findings":[]}'
    mock_client.last_validation_error = None

    exit_code = run_try_llm(config=config, client=mock_client)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "super-secret-api-key-123" not in captured.out
    assert "super-secret-api-key-123" not in captured.err
    assert "Elapsed time:" in captured.out
    assert "Raw Model Response" in captured.out
    assert "Hardcoded database password" in captured.out


def test_run_try_llm_reports_invalid_json_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = load_config(
        {
            "GITHUB_TOKEN": "gh-tok",
            "GITHUB_WEBHOOK_SECRET": "gh-sec",
            "LLM_PROVIDER": "gemini",
            "LLM_API_KEY": "super-secret-api-key-123",
            "LLM_MODEL": "gemini-4-hydrogen",
        }
    )

    mock_client = MagicMock()
    mock_client.review_file.return_value = ReviewResult(summary="", findings=[])
    mock_client.last_raw_response = "{not-json"
    mock_client.last_validation_error = "Invalid JSON"

    exit_code = run_try_llm(config=config, client=mock_client)
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "Invalid JSON from Model" in captured.err
    assert "super-secret-api-key-123" not in captured.out
    assert "super-secret-api-key-123" not in captured.err
