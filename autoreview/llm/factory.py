"""Factory for selecting the configured LLM provider client."""

from __future__ import annotations

from autoreview.config import AppConfig
from autoreview.llm.base import LLMClient
from autoreview.llm.fake import FakeLLM
from autoreview.llm.gemini import GeminiLLM


def create_llm_client(config: AppConfig) -> LLMClient:
    """Instantiate an LLMClient according to config.llm_provider."""
    if config.llm_provider == "fake":
        return FakeLLM()
    if config.llm_provider == "gemini":
        return GeminiLLM(
            api_key=config.llm_api_key,
            model=config.llm_model or "gemini-4-hydrogen",
            fallback_model=config.llm_fallback_model,
        )
    if config.llm_provider == "anthropic":
        raise NotImplementedError(
            "Anthropic provider is not implemented; set LLM_PROVIDER=gemini or fake."
        )
    raise ValueError(f"Unsupported LLM provider: {config.llm_provider}")
