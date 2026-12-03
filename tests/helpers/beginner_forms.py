"""Deterministic local dictionary port for Beginner form tests."""

from dataclasses import dataclass, field


@dataclass
class FormDictionaryFixture:
    rows: dict[str, list[dict]] = field(default_factory=dict)

    def records(self, term: str) -> list[dict]:
        return self.rows.get(term, [])
