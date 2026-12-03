"""One manual choice per sentence, with source-specific evidence kept together."""

from collections.abc import Sequence
from dataclasses import dataclass

from anki_builder_app.content.examples.beginner_forms import BeginnerFormContext
from anki_builder_app.languages.chinese.script import to_simplified

from .models import LearningSentence, SOURCE_BY_ID

_ORIGIN_LABELS = {"tatoeba": "Tatoeba", "kaikki": "Wiktionary", "leipzig": "Leipzig"}


@dataclass(frozen=True)
class LearningSentenceGroup:
    key: str
    records: tuple[LearningSentence, ...]

    @property
    def representative(self) -> LearningSentence:
        return self.records[0]

    @property
    def beginner_preference(self) -> float:
        levels = {row.level for row in self.records if row.level}
        if levels & {"1", "2", "3"}:
            return 0.025
        # An ungraded copy cannot hide another source's known higher level.
        return 0.0 if levels else 0.01

    def source_label(self, *, prefix: str = "") -> str:
        # Labels are presentation only; identity and ranking use structured records.
        labels = list(filter(None, prefix.split(" · ")))
        for row in self.records:
            level = f" L{row.level.replace('-', '–')}" if row.level else ""
            labels.append(SOURCE_BY_ID[row.source_id].label + level)
            if row.source_id == "hsk-annotated":
                origin = _ORIGIN_LABELS.get(row.origin.casefold())
                if origin:
                    labels.append(origin)
        unique: dict[str, str] = {}
        for label in labels:
            unique.setdefault(label.casefold(), label)
        return " · ".join(unique.values())


def group_learning_sentences(
    rows: Sequence[LearningSentence], context: BeginnerFormContext,
) -> tuple[LearningSentenceGroup, ...]:
    """Keep intact representatives after the caller's dictionary-form checks."""
    grouped: dict[str, list[LearningSentence]] = {}
    for row in rows:
        grouped.setdefault(to_simplified(row.text.strip()), []).append(row)
    return tuple(
        LearningSentenceGroup(key, tuple(sorted(records, key=lambda row: (
            context.evidence(row.text), not bool(row.translation.strip()),
        ))))
        for key, records in grouped.items()
    )
