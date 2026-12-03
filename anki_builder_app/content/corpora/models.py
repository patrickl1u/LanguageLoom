from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Example:
    zh: str
    en: str
    source: str
    ref: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SearchResult:
    example: Example
    score: float
    reasons: tuple[str, ...]

    @property
    def zh(self) -> str:
        return self.example.zh

    @property
    def en(self) -> str:
        return self.example.en

    @property
    def source(self) -> str:
        return self.example.source
