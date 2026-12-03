"""Indexed zhwiki evidence adapter for definition synthesis."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from collections.abc import Sequence

from anki_builder_app.content.definition_lookup import DefinitionEvidenceSentence
from anki_builder_app.content.examples.metadata import anki_example_field_metadata

from .index import ChineseOnlyIndexedCorpusSearcher, CorpusSearchSettings


@dataclass(frozen=True)
class IndexedZhwikiDefinitionEvidenceProvider:
    """Collect exact evidence from one immutable zhwiki index."""

    index_path: Path
    search_settings: CorpusSearchSettings

    def collect(
        self,
        terms: Sequence[str],
        *,
        limit: int,
        candidate_limit: int,
    ) -> tuple[DefinitionEvidenceSentence, ...]:
        """Return ordered, deduplicated evidence for the requested terms."""

        if limit < 1:
            raise ValueError("definition evidence limit must be at least 1")
        if not self.index_path.exists():
            raise FileNotFoundError(f"zhwiki index not found: {self.index_path}")

        settings = CorpusSearchSettings(
            candidate_limit=candidate_limit,
            query_timeout_seconds=self.search_settings.query_timeout_seconds,
            parallelism=self.search_settings.parallelism,
            debug=self.search_settings.debug,
        )
        searcher = ChineseOnlyIndexedCorpusSearcher(
            self.index_path,
            settings,
        )
        evidence: list[DefinitionEvidenceSentence] = []
        seen: set[str] = set()
        for lookup_term in terms:
            for match in searcher.search(lookup_term, limit=limit):
                text = " ".join(match.zh.split())
                if not text or text in seen:
                    continue
                seen.add(text)
                source = match.source or "zhwiki"
                example_source, example_flag = anki_example_field_metadata(
                    source=source,
                    flag=source,
                )
                evidence.append(
                    DefinitionEvidenceSentence(
                        index=len(evidence) + 1,
                        lookup_term=lookup_term,
                        zh=text,
                        translation=" ".join(match.en.split()),
                        source=source,
                        source_id="zhwiki",
                        ref=match.example.ref or "",
                        score=round(float(match.score), 3),
                        example_source=example_source,
                        example_flag=example_flag,
                    )
                )
                if len(evidence) >= limit:
                    return tuple(evidence)
        return tuple(evidence)


__all__ = ["IndexedZhwikiDefinitionEvidenceProvider"]
