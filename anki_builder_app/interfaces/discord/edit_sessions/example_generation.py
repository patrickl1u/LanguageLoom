"""Session-owned manual AI choices, separate from corpus and policy evidence."""

from dataclasses import dataclass, field, replace

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
)


@dataclass
class GeneratedExampleSet:
    corpus: tuple[SelectiveExampleCandidate, ...]
    generated: tuple[SelectiveExampleCandidate, ...]
    pool: tuple[SelectiveExampleCandidate, ...]
    showing_generated: bool = True


@dataclass
class ManualExampleGeneration:
    """Retain one AI batch per target; confirmed choices survive replacement."""

    sets: dict[str, GeneratedExampleSet] = field(default_factory=dict)
    generation: int = 0

    def publish(
        self,
        key: str,
        current: tuple[SelectiveExampleCandidate, ...],
        generated: tuple[SelectiveExampleCandidate, ...],
        confirmed: SelectiveExampleCandidate | None,
    ) -> tuple[SelectiveExampleCandidate, ...]:
        previous = self.sets.get(key)
        corpus = previous.corpus if previous and previous.pool == current else current
        self.generation += 1
        seen = {candidate.text.strip() for candidate in corpus}
        batch = []
        for candidate in generated:
            if candidate.text.strip() and candidate.text.strip() not in seen:
                seen.add(candidate.text.strip())
                batch.append(replace(candidate, option_id=f"{candidate.option_id}:ai:{self.generation}"))
        if not batch:
            return current
        pool = (*corpus, *batch)
        if confirmed is not None and confirmed not in pool:
            pool = (*pool, confirmed)
        self.sets[key] = GeneratedExampleSet(corpus, tuple(batch), pool)
        return pool

    def visible(
        self, key: str, current: tuple[SelectiveExampleCandidate, ...]
    ) -> tuple[SelectiveExampleCandidate, ...]:
        value = self.sets.get(key)
        if value is None or value.pool != current:
            return current
        return value.generated if value.showing_generated else value.corpus

    def alternate_label(self, key: str, current: tuple[SelectiveExampleCandidate, ...]) -> str:
        value = self.sets.get(key)
        if value is None or value.pool != current:
            return ""
        return "Back to corpus examples" if value.showing_generated else "Show AI examples"

    def switch(self, key: str) -> None:
        value = self.sets[key]
        value.showing_generated = not value.showing_generated
