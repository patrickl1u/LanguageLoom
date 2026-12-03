"""Disabled practice LLM provider."""

from __future__ import annotations

from anki_builder_app.practice.application.ports import LLMProviderError, PracticeLLMProvider


class DisabledProvider(PracticeLLMProvider):
    """Provider used when practice LLM-backed exercises are not configured."""

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Raise a clear configuration error."""

        del system_prompt, user_prompt
        raise LLMProviderError(
            "The practice LLM is disabled. Set EXERCISES_LLM_PROVIDER=ollama or llama_cpp."
        )
