"""Tests for environment configuration loading and validation."""

from __future__ import annotations

import logging

import pytest

from autoreview.config import ConfigError, load_config


def test_load_config_fails_fast_when_empty() -> None:
    with pytest.raises(ConfigError) as exc_info:
        load_config({})

    message = str(exc_info.value)
    for var_name in ("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL"):
        assert var_name in message
    assert "GITHUB_TOKEN" not in message
    assert "GITHUB_WEBHOOK_SECRET" not in message


@pytest.mark.parametrize("provider", ["gemini", "anthropic"])
def test_load_config_fails_fast_when_live_provider_missing_llm_vars(
    provider: str,
) -> None:
    with pytest.raises(ConfigError) as exc_info:
        load_config(
            {
                "LLM_PROVIDER": provider,
                "GITHUB_TOKEN": "ghp_secret",
                "GITHUB_WEBHOOK_SECRET": "sec",
            }
        )

    message = str(exc_info.value)
    assert "GITHUB_TOKEN" not in message
    assert "GITHUB_WEBHOOK_SECRET" not in message
    assert "LLM_API_KEY" in message
    assert "LLM_MODEL" in message


@pytest.mark.parametrize("provider", ["gemini", "anthropic"])
@pytest.mark.parametrize(
    ("extra_env", "expected_missing", "expected_present"),
    [
        ({}, ("GITHUB_TOKEN", "GITHUB_WEBHOOK_SECRET"), ()),
        (
            {"GITHUB_WEBHOOK_SECRET": "sec"},
            ("GITHUB_TOKEN",),
            ("GITHUB_WEBHOOK_SECRET",),
        ),
        (
            {"GITHUB_TOKEN": "ghp_tok"},
            ("GITHUB_WEBHOOK_SECRET",),
            ("GITHUB_TOKEN",),
        ),
    ],
)
def test_load_config_warns_when_github_vars_missing_for_live_provider(
    caplog: pytest.LogCaptureFixture,
    provider: str,
    extra_env: dict[str, str],
    expected_missing: tuple[str, ...],
    expected_present: tuple[str, ...],
) -> None:
    env = {
        "LLM_PROVIDER": provider,
        "LLM_API_KEY": "llm-secret",
        "LLM_MODEL": "some-model",
        **extra_env,
    }
    with caplog.at_level(logging.WARNING):
        config = load_config(env)

    assert config.llm_provider == provider
    assert config.webhook_configured is False
    assert config.missing_webhook_vars() == expected_missing
    for var_name in expected_missing:
        assert var_name in caplog.text
    for var_name in expected_present:
        assert var_name not in caplog.text


def test_load_config_no_warning_when_webhook_configured(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        config = load_config(
            {
                "LLM_PROVIDER": "gemini",
                "LLM_API_KEY": "key",
                "LLM_MODEL": "gemini-4-hydrogen",
                "GITHUB_TOKEN": "ghp_tok",
                "GITHUB_WEBHOOK_SECRET": "sec",
            }
        )

    assert config.webhook_configured is True
    assert config.missing_webhook_vars() == ()
    assert caplog.records == []


def test_load_config_fake_mode_uses_defaults() -> None:
    config = load_config({"LLM_PROVIDER": "fake"})

    assert config.llm_provider == "fake"
    assert config.database_url == "sqlite:///data/autoreview.db"
    assert config.max_files_per_review == 25
    assert config.max_patch_lines == 600
    assert config.min_severity_to_post == "minor"
    assert config.dashboard_password is None
    assert config.log_level == "INFO"
    assert config.testing is False


def test_load_config_testing_mode_allows_empty_env() -> None:
    config = load_config({}, testing=True)

    assert config.llm_provider == "fake"
    assert config.testing is True


def test_load_config_live_mode_with_overrides() -> None:
    config = load_config(
        {
            "GITHUB_TOKEN": "tok-123",
            "GITHUB_WEBHOOK_SECRET": "sec-456",
            "LLM_PROVIDER": "ANTHROPIC",
            "LLM_API_KEY": "key-789",
            "LLM_MODEL": "claude-sonnet-4-5",
            "DATABASE_URL": "sqlite:///custom.db",
            "MAX_FILES_PER_REVIEW": "10",
            "MAX_PATCH_LINES": "300",
            "MIN_SEVERITY_TO_POST": "MAJOR",
            "DASHBOARD_PASSWORD": "dash-password",
            "LOG_LEVEL": "debug",
        }
    )

    assert config.github_token == "tok-123"
    assert config.github_webhook_secret == "sec-456"
    assert config.llm_provider == "anthropic"
    assert config.llm_api_key == "key-789"
    assert config.llm_model == "claude-sonnet-4-5"
    assert config.database_url == "sqlite:///custom.db"
    assert config.max_files_per_review == 10
    assert config.max_patch_lines == 300
    assert config.min_severity_to_post == "major"
    assert config.dashboard_password == "dash-password"
    assert config.log_level == "DEBUG"


def test_load_config_blank_dashboard_password_is_none() -> None:
    config = load_config({"LLM_PROVIDER": "fake", "DASHBOARD_PASSWORD": "   "})
    assert config.dashboard_password is None


def test_load_config_fallback_model_is_optional_with_no_default() -> None:
    default_cfg = load_config({"LLM_PROVIDER": "fake"})
    assert default_cfg.llm_fallback_model is None

    blank_cfg = load_config({"LLM_PROVIDER": "fake", "LLM_FALLBACK_MODEL": "  "})
    assert blank_cfg.llm_fallback_model is None

    set_cfg = load_config(
        {"LLM_PROVIDER": "fake", "LLM_FALLBACK_MODEL": "gemini-3.5-flash-lite"}
    )
    assert set_cfg.llm_fallback_model == "gemini-3.5-flash-lite"


@pytest.mark.parametrize(
    "overrides",
    [
        {"LLM_PROVIDER": "openai"},
        {"LLM_PROVIDER": "fake", "MAX_FILES_PER_REVIEW": "0"},
        {"LLM_PROVIDER": "fake", "MAX_PATCH_LINES": "not-an-int"},
        {"LLM_PROVIDER": "fake", "MIN_SEVERITY_TO_POST": "unknown"},
        {"LLM_PROVIDER": "fake", "LOG_LEVEL": "VERBOSE"},
    ],
)
def test_load_config_rejects_invalid_values(overrides: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        load_config(overrides)


def test_secrets_are_excluded_from_repr_and_str() -> None:
    config = load_config(
        {
            "GITHUB_TOKEN": "super-secret-gh-token",
            "GITHUB_WEBHOOK_SECRET": "super-secret-webhook",
            "LLM_PROVIDER": "gemini",
            "LLM_API_KEY": "super-secret-llm-key",
            "LLM_MODEL": "gemini-2.5-flash",
            "DASHBOARD_PASSWORD": "super-secret-dashboard-pw",
        }
    )

    rendered = f"{config!r} {config!s}"
    assert "super-secret-gh-token" not in rendered
    assert "super-secret-webhook" not in rendered
    assert "super-secret-llm-key" not in rendered
    assert "super-secret-dashboard-pw" not in rendered
