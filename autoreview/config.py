"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

LLMProvider = Literal["gemini", "anthropic", "fake"]
SeverityLevel = Literal["critical", "major", "minor", "nit", "info"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

_REQUIRED_IN_LIVE_MODE: tuple[tuple[str, str], ...] = (
    ("GITHUB_TOKEN", "github_token"),
    ("GITHUB_WEBHOOK_SECRET", "github_webhook_secret"),
    ("LLM_API_KEY", "llm_api_key"),
    ("LLM_MODEL", "llm_model"),
)


class ConfigError(ValueError):
    """Raised when required environment variables are missing or invalid."""


class AppConfig(BaseModel):
    """Validated runtime configuration for AutoReview."""

    # Hide input values in Pydantic errors so secrets never leak in tracebacks.
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    github_token: str = Field(default="", repr=False)
    github_webhook_secret: str = Field(default="", repr=False)
    llm_provider: LLMProvider = "gemini"
    llm_api_key: str = Field(default="", repr=False)
    llm_model: str = ""
    llm_fallback_model: str | None = None
    database_url: str = "sqlite:///data/autoreview.db"
    max_files_per_review: int = Field(default=25, gt=0)
    max_patch_lines: int = Field(default=600, gt=0)
    min_severity_to_post: SeverityLevel = "minor"
    dashboard_password: str | None = Field(default=None, repr=False)
    log_level: LogLevel = "INFO"
    testing: bool = False

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("llm_provider", "min_severity_to_post", mode="before")
    @classmethod
    def _normalize_lowercase_enum(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("dashboard_password", "llm_fallback_model", mode="before")
    @classmethod
    def _empty_optional_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


def _get_env(env: Mapping[str, str], name: str) -> str | None:
    """Return stripped environment variable value, or None if unset or blank."""
    raw = env.get(name)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def load_config(
    environ: Mapping[str, str] | None = None,
    *,
    testing: bool = False,
) -> AppConfig:
    """Load and validate application configuration from environment variables.

    Fails fast with a ConfigError listing missing variables unless running in
    fake mode (LLM_PROVIDER=fake) or test mode (testing=True).
    """
    env = os.environ if environ is None else environ

    raw_provider = _get_env(env, "LLM_PROVIDER")
    if raw_provider is None:
        if not testing:
            # Fail fast with all missing keys when LLM_PROVIDER is unset.
            missing = ["LLM_PROVIDER"]
            for env_name, _ in _REQUIRED_IN_LIVE_MODE:
                if _get_env(env, env_name) is None:
                    missing.append(env_name)
            raise ConfigError(
                "Missing required environment variable(s): "
                + ", ".join(missing)
                + ". Set LLM_PROVIDER=fake for local fake mode."
            )
        provider_value = "fake"
    else:
        provider_value = raw_provider.lower()

    is_fake_or_test = testing or provider_value == "fake"

    if not is_fake_or_test:
        missing = [
            env_name
            for env_name, _ in _REQUIRED_IN_LIVE_MODE
            if _get_env(env, env_name) is None
        ]
        if missing:
            raise ConfigError(
                "Missing required environment variable(s): "
                + ", ".join(missing)
                + ". Set LLM_PROVIDER=fake for local fake mode."
            )

    raw_values: dict[str, object] = {
        "llm_provider": provider_value,
        "testing": testing,
    }

    optional_string_fields = (
        ("GITHUB_TOKEN", "github_token"),
        ("GITHUB_WEBHOOK_SECRET", "github_webhook_secret"),
        ("LLM_API_KEY", "llm_api_key"),
        ("LLM_MODEL", "llm_model"),
        ("LLM_FALLBACK_MODEL", "llm_fallback_model"),
        ("DATABASE_URL", "database_url"),
        ("MAX_FILES_PER_REVIEW", "max_files_per_review"),
        ("MAX_PATCH_LINES", "max_patch_lines"),
        ("MIN_SEVERITY_TO_POST", "min_severity_to_post"),
        ("DASHBOARD_PASSWORD", "dashboard_password"),
        ("LOG_LEVEL", "log_level"),
    )
    for env_name, field_name in optional_string_fields:
        value = _get_env(env, env_name)
        if value is not None:
            raw_values[field_name] = value

    try:
        return AppConfig(**raw_values)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration: {exc}") from exc
