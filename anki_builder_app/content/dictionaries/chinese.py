"""High-level Chinese dictionary APIs composed from Kaikki, CEDICT, and Unihan."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from anki_builder_app.languages.chinese import pinyin as chinese_pinyin
from anki_builder_app.languages.chinese.script import cc_s2t, cc_t2s
from anki_builder_app.languages.packs import (
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionaryMatchKind,
    DictionarySuggestion,
    DictionarySuggestionReason,
)

from . import entries
from .cedict import CedictSource
from .kaikki import ChineseKaikkiSource
from .unihan import UnihanSource


@dataclass(frozen=True)
class _ResolvedCandidate:
    entries: tuple[dict, ...]
    matched_term: str
    kind: DictionaryMatchKind


def _resolve_candidates(
    candidates: list[tuple[str, DictionaryMatchKind]],
    kaikki_source: ChineseKaikkiSource,
) -> _ResolvedCandidate | None:
    """Resolve candidates, following only forms declared by the dictionary."""

    fallback_entries: list[dict] = []
    fallback_candidate = ""
    fallback_kind: DictionaryMatchKind = "exact"
    fallback_score = -1
    partial_entries: list[dict] = []

    seen_candidates = {candidate for candidate, _kind in candidates}
    for candidate, kind in candidates:
        rows = [entry for entry in kaikki_source.fetch_entries(candidate) if entry.get("lang_code") == "zh"]
        if not rows:
            continue
        partial_entries.extend(rows)
        sorted_entries = entries.sort_entries(rows)
        informative = [entry for entry in sorted_entries if not entries.entry_is_redirectish(entry)]
        if informative:
            return _ResolvedCandidate(tuple(informative), candidate, kind)
        score = max((entries.entry_score(entry) for entry in sorted_entries), default=-1)
        if score > fallback_score:
            fallback_entries = sorted_entries
            fallback_candidate = candidate
            fallback_kind = kind
            fallback_score = score

    extra_candidates: list[str] = []
    for entry in partial_entries:
        for form in entry.get("forms", []):
            value = str(form.get("form") or "").strip()
            if value and value not in seen_candidates:
                seen_candidates.add(value)
                extra_candidates.append(value)
        redirects = entry.get("redirects") or []
        if isinstance(redirects, str):
            redirects = [redirects]
        for redirect in redirects:
            value = str(redirect).strip()
            if value and value not in seen_candidates:
                seen_candidates.add(value)
                extra_candidates.append(value)

    for candidate in extra_candidates:
        rows = [entry for entry in kaikki_source.fetch_entries(candidate) if entry.get("lang_code") == "zh"]
        if not rows:
            continue
        sorted_entries = entries.sort_entries(rows)
        informative = [entry for entry in sorted_entries if not entries.entry_is_redirectish(entry)]
        if informative:
            return _ResolvedCandidate(tuple(informative), candidate, "dictionary-redirect")
        score = max((entries.entry_score(entry) for entry in sorted_entries), default=-1)
        if score > fallback_score:
            fallback_entries = sorted_entries
            fallback_candidate = candidate
            fallback_kind = "dictionary-redirect"
            fallback_score = score

    if not fallback_entries:
        return None
    return _ResolvedCandidate(tuple(fallback_entries), fallback_candidate, fallback_kind)


def resolve_entries(
    term: str,
    kaikki_source: ChineseKaikkiSource,
    *,
    policy: DictionaryLookupPolicy,
) -> DictionaryLookupResult:
    """Return an authoritative Chinese match and an optional unique suggestion."""

    trad = cc_s2t.convert(term)
    simp = cc_t2s.convert(trad)
    authoritative_candidates = entries.authoritative_lookup_candidates(term, trad, simp)
    resolved = _resolve_candidates(authoritative_candidates, kaikki_source)
    if resolved is not None:
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(resolved.matched_term, resolved.entries, resolved.kind),
        )

    if policy is DictionaryLookupPolicy.AUTHORITATIVE_ONLY:
        return DictionaryLookupResult(requested_term=term)

    suggestions: dict[str, tuple[_ResolvedCandidate, DictionarySuggestionReason]] = {}
    for candidate, reason in entries.heuristic_lookup_candidates(authoritative_candidates):
        heuristic_match = _resolve_candidates([(candidate, "exact")], kaikki_source)
        if heuristic_match is None or not any(
            not entries.entry_is_redirectish(entry) for entry in heuristic_match.entries
        ):
            continue
        canonical_key = cc_t2s.convert(heuristic_match.matched_term)
        suggestions.setdefault(canonical_key, (heuristic_match, reason))

    if len(suggestions) != 1:
        return DictionaryLookupResult(requested_term=term)
    heuristic_match, reason = next(iter(suggestions.values()))
    return DictionaryLookupResult(
        requested_term=term,
        suggestion=DictionarySuggestion(
            heuristic_match.matched_term,
            heuristic_match.entries,
            reason,
        ),
    )


def extract_scripts(
    term: str,
    entry_rows: list[dict],
    cedict_source: CedictSource,
    matched_term: str = "",
) -> tuple[str, str, list[str]]:
    """Return traditional, simplified, and alternate traditional forms for a term."""
    base = matched_term or term
    trad = cc_s2t.convert(base)
    simp = cc_t2s.convert(trad)
    trad_found = False
    simp_found = False
    alt_trad: list[str] = []
    seen_trad: set[str] = set()
    expected_simp = simp or cc_t2s.convert(term)

    for entry in entry_rows:
        for form in entry.get("forms", []):
            tags = set(form.get("tags", []))
            value = str(form.get("form") or "").strip()
            if not value or not (tags & entries.CANONICAL_SCRIPT_TAGS):
                continue
            if "Traditional-Chinese" in tags:
                if cc_t2s.convert(value) != expected_simp:
                    continue
                if not trad_found:
                    trad = value
                    trad_found = True
                    seen_trad.add(value)
                elif value not in seen_trad:
                    seen_trad.add(value)
                    alt_trad.append(value)
            if "Simplified-Chinese" in tags and not simp_found:
                if cc_t2s.convert(value) == expected_simp or value == expected_simp:
                    simp = value
                    simp_found = True

    if matched_term and matched_term != term and (not trad_found or trad == term):
        if cc_t2s.convert(matched_term) == expected_simp:
            trad = matched_term
            simp = cc_t2s.convert(trad)

    if simp:
        for record in cedict_source.load().get(simp, []):
            cedict_trad = record.get("trad", "").strip()
            if cedict_trad == term or cc_t2s.convert(term) != simp:
                trad = cedict_trad
                break

    return trad, "" if trad == simp else simp, alt_trad


def has_tone_numbers(value: str) -> bool:
    """Return whether pinyin text contains tone numbers."""
    return bool(re.search(r"[a-zA-Z][1-5]", value))


def normalize_pinyin(pinyin: str, trad: str) -> str:
    """Return pinyin suitable for display and TTS alignment."""
    if not pinyin or has_tone_numbers(pinyin):
        return chinese_pinyin.joined_lazy_tone_pinyin(trad)
    return pinyin


def best_cedict(
    trad: str,
    simp: str,
    term: str,
    cedict_source: CedictSource,
) -> tuple[list[str], str]:
    """Return merged CC-CEDICT definitions and pinyin for a term."""
    return cedict_source.best(trad, simp, term)


def find_word_variants(
    term: str,
    cedict_source: CedictSource,
    unihan_source: UnihanSource,
) -> list[dict]:
    """Return likely duplicate or related written forms for a word."""
    cedict_index = cedict_source.load()
    unihan_index = unihan_source.load()
    base_glosses = cedict_source.real_glosses(term)
    if not base_glosses:
        for record in cedict_index.get(term, []):
            base_glosses.extend(record["glosses"])
    seen = {term}
    results: list[dict] = []
    for index, char in enumerate(term):
        for variant_char in _all_char_variants(char, cedict_source, unihan_source):
            candidate = term[:index] + variant_char + term[index + 1 :]
            if candidate in seen:
                continue
            seen.add(candidate)
            records = cedict_index.get(candidate, [])
            in_unihan = any(candidate in chars for chars in unihan_index.get(char, {}).values()) or any(
                char in chars for chars in unihan_index.get(candidate, {}).values()
            )
            if not records and not in_unihan:
                continue
            candidate_glosses = cedict_source.real_glosses(candidate)
            is_same_word = not candidate_glosses or _glosses_overlap(base_glosses or candidate_glosses, candidate_glosses)
            if not is_same_word:
                continue
            strict = unihan_source.is_strict_glyph_variant(char, variant_char)
            results.append({"form": candidate, "relation": "duplicate" if strict else "related"})
    return results


def useful_alt_forms(
    term: str,
    trad: str,
    simp: str,
    kaikki_source: ChineseKaikkiSource,
    cedict_source: CedictSource,
    unihan_source: UnihanSource,
) -> list[str]:
    """Return useful alternate written forms for display."""
    already_shown = {trad, simp, ""}
    results: list[str] = []
    for variant in find_word_variants(term, cedict_source, unihan_source):
        form = variant["form"]
        if form in already_shown or form == simp:
            continue
        results.append(form)
    for form in kaikki_alternative_forms(term, trad, simp, kaikki_source):
        if form not in results:
            results.append(form)
    return results


def kaikki_alternative_forms(
    term: str,
    trad: str,
    simp: str,
    kaikki_source: ChineseKaikkiSource,
) -> list[str]:
    """Return Kaikki alternative script forms for a term."""
    already_shown = {term, trad, simp, ""}
    results: list[str] = []
    for entry in kaikki_source.fetch_entries(term):
        if entry.get("lang_code") != "zh":
            continue
        for form in entry.get("forms", []):
            tags = set(form.get("tags", []))
            value = str(form.get("form") or "").strip()
            if "alternative" not in tags:
                continue
            if not (tags & entries.CANONICAL_SCRIPT_TAGS):
                continue
            if value in already_shown or value in results:
                continue
            results.append(value)
    return results


def char_breakdown(
    trad: str,
    simp: str,
    kaikki_source: ChineseKaikkiSource,
    cedict_source: CedictSource,
) -> str:
    """Return an HTML character breakdown for a term."""
    trad_chars = _han_chars(trad)
    simp_chars = _han_chars(simp)
    pairs = (
        list(zip(trad_chars, simp_chars, strict=True))
        if simp and len(trad_chars) == len(simp_chars)
        else [(char, char) for char in trad_chars]
    )
    lines: list[str] = []
    for display, lookup in pairs:
        candidates = list({display, lookup} - {""})
        gloss = ""
        for candidate in candidates:
            gloss = _char_gloss(candidate, kaikki_source, cedict_source)
            if gloss:
                break
        if gloss:
            lines.append(html.escape(f"{display}: {gloss}"))
    return "<br>".join(lines)


def _all_char_variants(
    ch: str,
    cedict_source: CedictSource,
    unihan_source: UnihanSource,
) -> set[str]:
    return (unihan_source.char_variants(ch) | cedict_source.char_variants(ch)) - {ch}


def _glosses_overlap(left: list[str], right: list[str]) -> bool:
    return bool(_gloss_words(left) & _gloss_words(right))


def _gloss_words(glosses: list[str]) -> set[str]:
    tokens: set[str] = set()
    for gloss in glosses:
        tokens.update(re.findall(r"[a-z]+", gloss.lower()))
    return tokens - {"a", "an", "the", "of", "to", "in", "for", "and", "or"}


def _han_chars(value: str) -> list[str]:
    return [char for char in value if "一" <= char <= "鿿"]


def _char_gloss(
    ch: str,
    kaikki_source: ChineseKaikkiSource,
    cedict_source: CedictSource,
) -> str:
    lookup = resolve_entries(
        ch,
        kaikki_source,
        policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
    )
    for entry in lookup.match.entries if lookup.match else ():
        for definition in entries.extract_all_definitions(entry):
            if re.match(r"(variant of|see |used in )", definition, re.IGNORECASE):
                continue
            return definition.split(" ; ")[0]
    for candidate in [ch, cc_t2s.convert(ch)]:
        definitions, _pinyin = cedict_source.lookup(candidate)
        for definition in definitions:
            if re.match(r"(variant of|see |used in |surname |given name|family name)", definition, re.IGNORECASE):
                continue
            return definition.split(" ; ")[0]
    return ""
