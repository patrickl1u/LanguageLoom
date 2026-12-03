"""Display-only translation state retained for the lifetime of one session."""

from dataclasses import dataclass, field
import asyncio


@dataclass
class ExampleTranslationCache:
    # Cache translator output only: different candidates may have different fallbacks.
    english: dict[str, str] = field(default_factory=dict)
    pending: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    generation: int = 0
    show_english: bool = False
