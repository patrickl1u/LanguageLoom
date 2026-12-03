"""Search and analyze corpus sentences for 務實 as an adjective."""

from __future__ import annotations

import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.corpora.hanlp_filter import (
    find_term_match,
    pos_tag_sentence,
    sentence_has_valid_term,
)
from anki_builder_app.content.corpora.index import CorpusSearchSettings, IndexedCorpusSearcher
from anki_builder_app.languages.chinese.script import to_simplified

TERM = "\u52d9\u5be6"
CARD_POS = "Adj"
SEARCH_LIMIT = 12
CORPUS_CONFIG = load_app_config().corpus
RUN_LIVE_CORPUS = os.getenv("ANKI_BUILDER_LIVE_CORPUS", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")


@dataclass(frozen=True)
class CandidateAnalysis:
    """A scored corpus candidate with POS-analysis metadata."""

    index_name: str
    query: str
    source: str
    ref: str
    score: float
    zh: str
    en: str
    tag: str | None
    match_mode: str | None
    pos_valid: bool


def search_terms() -> list[str]:
    """Return traditional and simplified search forms for the requested term."""
    forms = [TERM, to_simplified(TERM)]
    return list(dict.fromkeys(form for form in forms if form))


def analyze_index(index_path: Path, query: str, *, limit: int = SEARCH_LIMIT) -> list[CandidateAnalysis]:
    """Return candidate sentence analyses for one corpus index."""
    if not index_path.exists():
        raise FileNotFoundError(f"Corpus index not found: {index_path}")

    searcher = IndexedCorpusSearcher(
        index_path,
        CorpusSearchSettings(
            candidate_limit=100_000,
            query_timeout_seconds=0.0,
            parallelism=1,
            debug=False,
        ),
    )
    results = searcher.search(query, limit=limit)
    analyses: list[CandidateAnalysis] = []
    for result in results:
        tagged = pos_tag_sentence(result.zh)
        match = find_term_match(tagged, query) if tagged else None
        analyses.append(
            CandidateAnalysis(
                index_name=index_path.name,
                query=query,
                source=result.source,
                ref=result.example.ref,
                score=result.score,
                zh=result.zh,
                en=result.en,
                tag=match.tag if match is not None else None,
                match_mode=match.mode if match is not None else None,
                pos_valid=sentence_has_valid_term(result.zh, query, card_pos=CARD_POS),
            )
        )
    return analyses


def analyze_all_indexes() -> list[CandidateAnalysis]:
    """Return candidate analyses from general and literary corpus indexes."""
    analyses: list[CandidateAnalysis] = []
    for index_path in [CORPUS_CONFIG.general_index_path, CORPUS_CONFIG.literary_index_path]:
        for query in search_terms():
            analyses.extend(analyze_index(index_path, query))
    return analyses


def missing_indexes() -> tuple[Path, ...]:
    """Return required corpus indexes that are not available in this checkout."""
    return tuple(
        path
        for path in (CORPUS_CONFIG.general_index_path, CORPUS_CONFIG.literary_index_path)
        if not path.exists()
    )


def print_analysis(analyses: list[CandidateAnalysis]) -> None:
    """Print a readable report for manual corpus example review."""
    print(f"\nCorpus analysis for {TERM!r} as {CARD_POS}")
    print(f"Data store: {CORPUS_CONFIG.data_dir}")
    for index, item in enumerate(analyses, start=1):
        status = "PASS" if item.pos_valid else "REJECT"
        print(
            f"\n{index}. [{status}] query={item.query} {item.index_name} {item.source} {item.ref} "
            f"score={item.score:.3f} tag={item.tag or 'NA'} match={item.match_mode or 'NA'}"
        )
        print(f"ZH: {item.zh}")
        print(f"EN: {item.en}")


@unittest.skipUnless(RUN_LIVE_CORPUS, "set ANKI_BUILDER_LIVE_CORPUS=1 to run live corpus probes")
class WushiCorpusSearchTests(unittest.TestCase):
    """Verify and report corpus search behavior for 務實 as an adjective."""

    def require_indexes(self) -> None:
        missing = missing_indexes()
        if missing:
            paths = ", ".join(str(path) for path in missing)
            self.skipTest(f"Corpus indexes not available: {paths}")

    def test_indexes_exist(self) -> None:
        self.require_indexes()
        self.assertTrue(CORPUS_CONFIG.general_index_path.exists())
        self.assertTrue(CORPUS_CONFIG.literary_index_path.exists())

    def test_wushi_search_returns_candidates(self) -> None:
        self.require_indexes()
        analyses = analyze_all_indexes()
        print_analysis(analyses)
        self.assertGreater(len(analyses), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
