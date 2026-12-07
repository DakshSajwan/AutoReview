"""Tests for the Flask application factory and /healthz endpoint."""

from __future__ import annotations

import logging
from pathlib import Path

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


def test_create_app_starts_with_warning_without_github_creds_for_live_provider(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_API_KEY", "test-llm-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'dash.db'}")

    with caplog.at_level(logging.WARNING):
        app = create_app()

    assert "GITHUB_TOKEN" in caplog.text
    assert "GITHUB_WEBHOOK_SECRET" in caplog.text

    client = app.test_client()
    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/api/stats").status_code == 200

    webhook_resp = client.post("/webhook", json={"zen": "ping"})
    assert webhook_resp.status_code == 503
    assert "webhook not configured" in webhook_resp.get_json()["error"].lower()


def test_create_app_live_provider_still_requires_llm_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_tok")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "sec")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)

    with pytest.raises(ConfigError) as exc_info:
        create_app()

    assert "LLM_API_KEY" in str(exc_info.value)
    assert "LLM_MODEL" in str(exc_info.value)


def test_fake_provider_runs_demo_without_any_keys(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for var_name in (
        "GITHUB_TOKEN",
        "GITHUB_WEBHOOK_SECRET",
        "LLM_API_KEY",
        "LLM_MODEL",
        "DASHBOARD_PASSWORD",
    ):
        monkeypatch.delenv(var_name, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'demo.db'}")

    app = create_app()
    client = app.test_client()

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}

    assert client.get("/").status_code == 200
    assert client.get("/api/stats").status_code == 200
