"""Practice text generation through the injected external chat boundary."""

from anki_builder_app.content.llm.ports import ChatClient
from anki_builder_app.external.calls import ExternalCallError
from anki_builder_app.practice.application.ports import LLMProviderError


class GatewayPracticeProvider:
    def __init__(self, client: ChatClient, model: str, timeout_seconds: float) -> None:
        if not model.strip():
            raise ValueError("EXERCISES_LLM_MODEL or LLM_MODEL is required for gateway practice")
        self.client = client
        self.model = model
        self.timeout_seconds = timeout_seconds

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        try:
            return self.client.text_chat(
                operation="practice", model=self.model, messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ], options={}, timeout_seconds=self.timeout_seconds, deadline_monotonic=None,
            )
        except ExternalCallError as exc:
            raise LLMProviderError(f"Practice inference failed ({exc.kind.value})") from exc

    def close(self) -> None:
        """The application owns the injected HTTP client's lifetime."""
