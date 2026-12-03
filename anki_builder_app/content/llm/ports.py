"""Content inference contracts without model lifecycle ownership."""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol


class ChatClient(Protocol):
    def text_chat(
        self, *, operation: str, model: str, messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any], timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str: ...

    def chat(
        self, *, operation: str, model: str, messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any], timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str: ...

    def schema_chat(
        self, *, operation: str, model: str, messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object], options: Mapping[str, Any],
        timeout_seconds: float, deadline_monotonic: float | None,
    ) -> Mapping[str, object]: ...
