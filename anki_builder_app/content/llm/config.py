"""Explicit endpoint and sampling policy for externally managed inference."""

from dataclasses import dataclass, field
import hashlib
import json
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class ChatEndpointConfig:
    provider: str
    base_url: str
    api_mode: str = "chat_completions"
    sampling_profile: str = "vllm"
    api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.provider not in {"ollama", "vllm", "litellm", "openai"}:
            raise ValueError("LLM_PROVIDER must be ollama, vllm, litellm or openai")
        parsed = urlsplit(self.base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("LLM_BASE_URL must be an HTTP URL without credentials, query or fragment")
        if self.api_mode not in {"chat_completions", "responses"}:
            raise ValueError("LLM_API_MODE must be chat_completions or responses")
        if self.sampling_profile not in {"vllm", "provider_defaults"}:
            raise ValueError("LLM_SAMPLING_PROFILE must be vllm or provider_defaults")
        if self.provider == "ollama" and (self.api_mode != "chat_completions" or self.api_key):
            raise ValueError("The Ollama transport does not accept OpenAI mode or API-key settings")

    @property
    def cache_namespace(self) -> str:
        if self.provider == "ollama":
            return "ollama"
        identity = json.dumps((self.provider, self.base_url, self.api_mode, self.sampling_profile))
        return self.provider + "-" + hashlib.sha256(identity.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class LlmConfig:
    endpoint: ChatEndpointConfig
    model: str
