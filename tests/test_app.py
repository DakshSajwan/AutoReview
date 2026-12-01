"""Tests for the Flask application factory and /healthz endpoint."""

from __future__ import annotations

import pytest

from autoreview.app import create_app
from autoreview.config import ConfigError, load_config


def test_healthz_returns_ok_in_testing_mode() -> None:
    app = create_app(testing=True)
    client = app.test_client()

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_healthz_returns_ok_in_fake_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    app = create_app()
    client = app.test_client()

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_create_app_fails_fast_without_required_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var_name in (
        "LLM_PROVIDER",
        "GITHUB_TOKEN",
        "GITHUB_WEBHOOK_SECRET",
        "LLM_API_KEY",
        "LLM_MODEL",
    ):
        monkeypatch.delenv(var_name, raising=False)

    with pytest.raises(ConfigError):
        create_app()


def test_create_app_uses_explicit_config_without_global_state() -> None:
    cfg_a = load_config({"LLM_PROVIDER": "fake", "MAX_FILES_PER_REVIEW": "5"})
    cfg_b = load_config({"LLM_PROVIDER": "fake", "MAX_FILES_PER_REVIEW": "12"})

    app_a = create_app(config=cfg_a)
    app_b = create_app(config=cfg_b)

    assert app_a.extensions["autoreview_config"].max_files_per_review == 5
    assert app_b.extensions["autoreview_config"].max_files_per_review == 12
