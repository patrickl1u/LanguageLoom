"""Corpus context retrieval for practice reading drills."""

from __future__ import annotations

import re
import html
from pathlib import Path

from anki_builder_app.content.corpora.index import CorpusSearchSettings, IndexedCorpusSearcher
from anki_builder_app.content.corpora.sqlite import connect_immutable
from anki_builder_app.languages.chinese.script import lookup_variants, to_simplified

from anki_builder_app.practice.application.ports import ReadingContextProvider
from anki_builder_app.practice.domain.models import PracticeCard


MAX_PASSAGE_SENTENCES = 5


class NullReadingContextProvider(ReadingContextProvider):
    """Context provider that always falls back to card examples."""

    def context_for_card(self, card: PracticeCard) -> str | None:
        """Return no context so callers use the card example."""
        return None

    def contexts_for_card(self, card: PracticeCard, limit: int = 5) -> list[tuple[str, str, str, str]]:
        """Return no prefetch candidates."""
        return []


class CorpusReadingContextProvider(ReadingContextProvider):
    """Find corpus rows around a card's current example sentence."""

    def __init__(
        self,
        *,
        indexes: tuple[tuple[Path, type[IndexedCorpusSearcher]], ...],
        search_settings: CorpusSearchSettings,
        before: int = 2,
        after: int = 2,
        search_limit: int = 50,
    ) -> None:
        self.before = max(0, before)
        self.after = max(0, after)
        self.search_limit = max(1, search_limit)
        self.indexes = indexes
        self.search_settings = search_settings

    def context_for_card(self, card: PracticeCard) -> str | None:
        """Return nearby corpus sentences around the card example."""
        target = _normalize_text(card.example_text)
        if not target:
            return None
        for term in _lookup_terms(card):
            context = self._context_for_term(card, term, target)
            if context:
                return context
        return None

    def contexts_for_card(self, card: PracticeCard, limit: int = 5) -> list[tuple[str, str, str, str]]:
        """Return varied nearby corpus passages for the card word."""
        contexts: list[tuple[str, str, str, str]] = []
        seen_refs: set[str] = set()
        for term in _lookup_terms(card):
            for index_path, searcher_cls in self.indexes:
                for source, ref, anchor in self._candidate_refs(index_path, searcher_cls, term):
                    if ref in seen_refs:
                        continue
                    seen_refs.add(ref)
                    passage = self._context_from_ref(index_path, ref)
                    if not passage:
                        continue
                    contexts.append((source, ref, _clean_sentence(anchor), passage))
                    if len(contexts) >= limit:
                        return contexts
        return contexts

    def _context_for_term(self, card: PracticeCard, term: str, target: str) -> str | None:
        for index_path, searcher_cls in self.indexes:
            match = self._matching_result_ref(index_path, searcher_cls, term, target)
            if match is None:
                continue
            context = self._context_from_ref(index_path, match)
            if context:
                return context
        return None

    def _matching_result_ref(
        self,
        index_path: Path,
        searcher_cls: type[IndexedCorpusSearcher],
        term: str,
        target: str,
    ) -> str | None:
        if not index_path.exists():
            return None
        direct_ref = _direct_matching_ref(index_path, term, target, self.search_limit)
        if direct_ref:
            return direct_ref
        try:
            results = searcher_cls(index_path, self.search_settings).search(
                term,
                limit=self.search_limit,
            )
        except Exception:
            return None
        for result in results:
            if _normalize_text(result.zh) == target:
                return result.example.ref
        for result in results:
            candidate = _normalize_text(result.zh)
            if candidate and (candidate in target or target in candidate):
                return result.example.ref
        return None

    def _context_from_ref(self, index_path: Path, ref: str) -> str | None:
        corpus_key, anchor_line_no = _parse_ref(ref)
        if corpus_key is None or anchor_line_no is None:
            return None
        start_line = max(1, anchor_line_no - self.before)
        end_line = anchor_line_no + self.after
        rows = _nearby_rows(index_path, corpus_key, start_line, end_line)
        sentence_rows = [(line_no, _clean_sentence(sentence)) for line_no, sentence in rows]
        sentence_rows = [(line_no, sentence) for line_no, sentence in sentence_rows if sentence]
        if len(sentence_rows) < 2:
            return None
        sentences = _dedupe_preserve_order(sentence_rows)
        return "\n".join(_limit_sentences_around_anchor(sentences, anchor_line_no, MAX_PASSAGE_SENTENCES))

    def _candidate_refs(
        self,
        index_path: Path,
        searcher_cls: type[IndexedCorpusSearcher],
        term: str,
    ) -> list[tuple[str, str, str]]:
        if not index_path.exists():
            return []
        try:
            results = searcher_cls(index_path, self.search_settings).search(
                term,
                limit=self.search_limit,
            )
        except Exception:
            return []
        refs: list[tuple[str, str, str]] = []
        for result in results:
            ref = result.example.ref
            if ref:
                refs.append((result.source, ref, result.zh))
        return refs


def _lookup_terms(card: PracticeCard) -> tuple[str, ...]:
    values = [card.simplified, card.traditional, *card.alt_forms]
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = value.strip()
        for candidate in lookup_variants(cleaned):
            if candidate and candidate not in seen:
                seen.add(candidate)
                out.append(candidate)
    return tuple(out)


def _nearby_rows(index_path: Path, corpus_key: str, start_line: int, end_line: int) -> list[tuple[int, str]]:
    connection = connect_immutable(index_path)
    try:
        rows = connection.execute(
            """
            SELECT line_no, zh
            FROM examples
            WHERE corpus_key = ?
              AND line_no BETWEEN ? AND ?
            ORDER BY line_no
            """,
            (corpus_key, start_line, end_line),
        ).fetchall()
    finally:
        connection.close()
    return [(int(row[0]), str(row[1])) for row in rows]


def _direct_matching_ref(index_path: Path, term: str, target: str, limit: int) -> str | None:
    connection = connect_immutable(index_path)
    try:
        rows = connection.execute(
            """
            SELECT corpus_key, line_no, zh
            FROM examples
            WHERE zh LIKE ?
            LIMIT ?
            """,
            (f"%{term}%", limit),
        ).fetchall()
    finally:
        connection.close()
    for corpus_key, line_no, sentence in rows:
        candidate = _normalize_text(str(sentence))
        if candidate == target or candidate in target or target in candidate:
            return f"{corpus_key}:{line_no}"
    return None


def _parse_ref(ref: str) -> tuple[str | None, int | None]:
    if ":" not in ref:
        return None, None
    corpus_key, raw_line_no = ref.rsplit(":", 1)
    try:
        return corpus_key, int(raw_line_no)
    except ValueError:
        return None, None


def _clean_sentence(sentence: str) -> str:
    unescaped = html.unescape(sentence.strip())
    return to_simplified(unescaped)


def _normalize_text(text: str) -> str:
    simplified = to_simplified(html.unescape(text))
    return re.sub(r"\s+", "", simplified).strip()


def _dedupe_preserve_order(values: list[tuple[int, str]]) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for line_no, value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append((line_no, value))
    return out


def _limit_sentences_around_anchor(
    sentence_rows: list[tuple[int, str]],
    anchor_line_no: int,
    max_sentences: int,
) -> list[str]:
    if len(sentence_rows) <= max_sentences:
        return [sentence for _, sentence in sentence_rows]
    anchor_index = next(
        (index for index, (line_no, _) in enumerate(sentence_rows) if line_no >= anchor_line_no),
        len(sentence_rows) // 2,
    )
    half_window = max_sentences // 2
    start = max(0, anchor_index - half_window)
    end = start + max_sentences
    if end > len(sentence_rows):
        end = len(sentence_rows)
        start = max(0, end - max_sentences)
    return [sentence for _, sentence in sentence_rows[start:end]]
