"""Tests for environment configuration loading and validation."""

from __future__ import annotations

import pytest

from autoreview.config import ConfigError, load_config


def test_load_config_fails_fast_when_empty() -> None:
    with pytest.raises(ConfigError) as exc_info:
        load_config({})

    message = str(exc_info.value)
    for var_name in (
        "LLM_PROVIDER",
        "GITHUB_TOKEN",
        "GITHUB_WEBHOOK_SECRET",
        "LLM_API_KEY",
        "LLM_MODEL",
    ):
        assert var_name in message


@pytest.mark.parametrize("provider", ["gemini", "anthropic"])
def test_load_config_fails_fast_when_live_provider_missing_secrets(
    provider: str,
) -> None:
    with pytest.raises(ConfigError) as exc_info:
        load_config({"LLM_PROVIDER": provider, "GITHUB_TOKEN": "ghp_secret"})

    message = str(exc_info.value)
    assert "GITHUB_TOKEN" not in message
    assert "GITHUB_WEBHOOK_SECRET" in message
    assert "LLM_API_KEY" in message
    assert "LLM_MODEL" in message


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
