"""Smoke tests ensuring every application module is importable."""

from __future__ import annotations

import importlib

import pytest

MODULES = [
    "autoreview",
    "autoreview.app",
    "autoreview.config",
    "autoreview.webhook",
    "autoreview.github_client",
    "autoreview.diff_parser",
    "autoreview.models",
    "autoreview.prompts",
    "autoreview.reviewer",
    "autoreview.worker",
    "autoreview.storage",
    "autoreview.llm",
    "autoreview.llm.base",
    "autoreview.llm.factory",
    "autoreview.llm.fake",
    "autoreview.llm.gemini",
    "autoreview.dashboard",
    "eval",
]


@pytest.mark.parametrize("module_name", MODULES)
def test_module_is_importable(module_name: str) -> None:
    module = importlib.import_module(module_name)
    assert module is not None
