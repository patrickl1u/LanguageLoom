"""JMdict lookup helpers for Japanese cards."""

from __future__ import annotations

import logging
import threading
import urllib.parse
from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Protocol

from anki_builder_app.languages import (
    DictionarySenseData,
    PronunciationOption,
    PronunciationProvenance,
    merge_pronunciation_options,
)
from anki_builder_app.languages.ja.sources.labels import SOURCE_JMDICT
from anki_builder_app.languages.ja.analysis.text import is_kana, slug, unique

logger = logging.getLogger(__name__)


class _JamdictLookupResult(Protocol):
    """JMdict result data consumed by the source adapter."""

    @property
    def entries(self) -> Sequence[object]:
        ...


class _JamdictClient(Protocol):
    """JMdict lookup operation consumed by the source adapter."""

    def lookup(self, term: str) -> _JamdictLookupResult:
        ...


class JamdictClientFactory(Protocol):
    """Construct thread-owned JMdict clients."""

    def create(self) -> _JamdictClient:
        """Return a new client for the calling thread."""


class InstalledJamdictClientFactory:
    """Construct Jamdict clients from the installed dictionary package."""

    def create(self) -> _JamdictClient:
        """Return a new SQLite-owning Jamdict client."""

        from jamdict import Jamdict

        return Jamdict()


class JapaneseJmDictSource:
    """Provide JMdict lookups through one SQLite client per calling thread."""

    def __init__(self, client_factory: JamdictClientFactory) -> None:
        self._client_factory = client_factory
        self._thread_state = threading.local()

    def lookup_entries(
        self,
        term: str,
        *,
        query: str = "",
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """Return normalized JMdict-style entries for a term."""

        cleaned = term.strip()
        if not cleaned or limit <= 0:
            return []
        try:
            result = self._client().lookup(cleaned)
        except Exception as exc:
            logger.warning("JMdict lookup failed for %r: %s", cleaned, exc)
            return []

        entries: list[dict[str, Any]] = []
        accepted_entry_count = 0
        for raw_entry in result.entries:
            if (
                _requires_exact_form_identity(cleaned)
                and not _raw_entry_contains_form(raw_entry, cleaned)
            ):
                continue
            entries.extend(_entries_from_raw(raw_entry, query=query or cleaned))
            accepted_entry_count += 1
            if accepted_entry_count >= limit:
                break
        return entries

    def source_url(self, term: str) -> str:
        """Return the public dictionary URL for one term."""

        return source_url(term)

    def _client(self) -> _JamdictClient:
        client = getattr(self._thread_state, "client", None)
        if client is None:
            client = self._client_factory.create()
            self._thread_state.client = client
        return client


def _entries_from_raw(raw_entry: Any, *, query: str) -> list[dict[str, Any]]:
    raw_kanji_forms = getattr(raw_entry, "kanji_forms", []) or []
    raw_kana_forms = getattr(raw_entry, "kana_forms", []) or []
    kanji_forms = _form_texts(raw_kanji_forms)
    kana_forms = _form_texts(raw_kana_forms)
    expression = _display_expression(
        raw_kanji_forms,
        raw_kana_forms,
        query,
    )
    pronunciation_options = _pronunciation_options(
        raw_kana_forms,
        expression=expression,
    )
    reading = _display_reading(
        [option.value for option in pronunciation_options],
        query,
    )
    if not expression and reading:
        expression = reading
    if not expression:
        return []

    grouped_senses: dict[str, list[Any]] = defaultdict(list)
    inherited_label = "Unspecified"
    for sense in getattr(raw_entry, "senses", []) or []:
        pos_values = getattr(sense, "pos", []) or []
        if pos_values:
            inherited_label = display_pos(pos_values)
        grouped_senses[inherited_label].append(sense)
    if not grouped_senses:
        grouped_senses["Unspecified"] = []

    entries: list[dict[str, Any]] = []
    for label, senses in grouped_senses.items():
        sense_data = _sense_data(
            senses,
            raw_kana_forms=raw_kana_forms,
            expression=expression,
        )
        if not sense_data:
            continue
        group_pronunciations = merge_pronunciation_options(
            *(sense.pronunciation_options for sense in sense_data),
        )
        if not group_pronunciations:
            group_pronunciations = pronunciation_options
        group_reading = _display_reading(
            [option.value for option in group_pronunciations],
            query,
        )
        alt_forms = unique([*kanji_forms, *kana_forms])
        entries.append(
            {
                "expression": expression,
                "kana": group_reading or reading,
                "pos": label,
                "pos_key": slug(label),
                "definitions": [sense.definition for sense in sense_data],
                "alt_forms": [
                    value
                    for value in alt_forms
                    if value and value not in {expression, group_reading or reading}
                ],
                "source_url": source_url(expression or query),
                "_source": SOURCE_JMDICT,
                "_jmdict_id": str(getattr(raw_entry, "idseq", "") or ""),
                "_pronunciation_options": group_pronunciations,
                "_sense_data": sense_data,
            }
        )
    return entries


def _form_texts(forms: list[Any]) -> list[str]:
    return unique(str(getattr(form, "text", "") or form).strip() for form in forms)


def _requires_exact_form_identity(term: str) -> bool:
    return any(
        "\u3040" <= character <= "\u30ff"
        or "\u3400" <= character <= "\u9fff"
        or character in {"\u3005", "\u3006", "\u30f6"}
        for character in term
    )


def _raw_entry_contains_form(raw_entry: Any, term: str) -> bool:
    forms = [
        *_form_texts(getattr(raw_entry, "kanji_forms", []) or []),
        *_form_texts(getattr(raw_entry, "kana_forms", []) or []),
    ]
    return term in forms


def _display_expression(
    raw_kanji_forms: list[Any],
    raw_kana_forms: list[Any],
    query: str,
) -> str:
    kanji_forms = _form_texts(raw_kanji_forms)
    kana_forms = _form_texts(raw_kana_forms)
    if query in kanji_forms:
        return query
    if is_kana(query):
        query_form = next(
            (
                form
                for form in raw_kana_forms
                if str(getattr(form, "text", "") or form).strip() == query
            ),
            None,
        )
        if query_form is not None and bool(getattr(query_form, "nokanji", False)):
            return query
        restrictions = _text_values(
            getattr(query_form, "restr", []) if query_form is not None else []
        )
        eligible_kanji = (
            [form for form in kanji_forms if form in restrictions]
            if restrictions
            else kanji_forms
        )
        preferred_kanji = next(
            (
                str(getattr(form, "text", "") or form).strip()
                for form in raw_kanji_forms
                if str(getattr(form, "text", "") or form).strip()
                in eligible_kanji
                and getattr(form, "pri", None)
            ),
            "",
        )
        if not preferred_kanji and restrictions:
            preferred_kanji = next(
                (form for form in eligible_kanji if form),
                "",
            )
        if preferred_kanji:
            return preferred_kanji
        return query if query in kana_forms else query
    return next((form for form in kanji_forms if form), "") or next((form for form in kana_forms if form), "")


def _display_reading(kana_forms: list[str], query: str) -> str:
    if query in kana_forms:
        return query
    return next((form for form in kana_forms if form), "")


def _sense_data(
    senses: list[Any],
    *,
    raw_kana_forms: list[Any],
    expression: str,
) -> tuple[DictionarySenseData, ...]:
    values: dict[str, DictionarySenseData] = {}
    for sense in senses:
        if not _sense_applies_to_expression(sense, expression):
            continue
        definition = _sense_definition(sense)
        if not definition:
            continue
        pronunciation_options = _pronunciation_options(
            raw_kana_forms,
            expression=expression,
            sense=sense,
        )
        usage_notes = _sense_usage_notes(sense)
        if _text_values(getattr(sense, "stagr", []) or []) and not pronunciation_options:
            continue
        key = definition.casefold()
        existing = values.get(key)
        values[key] = DictionarySenseData(
            definition=existing.definition if existing else definition,
            pronunciation_options=merge_pronunciation_options(
                existing.pronunciation_options if existing else (),
                pronunciation_options,
            ),
            usage_notes=tuple(
                unique(
                    [
                        *(existing.usage_notes if existing else ()),
                        *usage_notes,
                    ]
                )
            ),
        )
    return tuple(values.values())[:8]


def _sense_usage_notes(sense: Any) -> tuple[str, ...]:
    categories = (
        ("Usage", "misc"),
        ("Domain", "field"),
        ("Dialect", "dial"),
        ("Note", "info"),
    )
    return tuple(
        unique(
            f"{label}: {value}"
            for label, attribute in categories
            for value in _text_values(getattr(sense, attribute, []) or [])
        )
    )


def _sense_definition(sense: Any) -> str:
    glosses = [
        str(getattr(gloss, "text", "") or gloss).strip()
        for gloss in getattr(sense, "gloss", []) or []
        if str(getattr(gloss, "text", "") or gloss).strip()
    ]
    return " ; ".join(glosses[:3])


def _sense_applies_to_expression(sense: Any, expression: str) -> bool:
    restrictions = _text_values(getattr(sense, "stagk", []) or [])
    return not restrictions or expression in restrictions


def _pronunciation_options(
    raw_kana_forms: list[Any],
    *,
    expression: str,
    sense: Any | None = None,
) -> tuple[PronunciationOption, ...]:
    sense_readings = set(
        _text_values(getattr(sense, "stagr", []) if sense is not None else [])
    )
    options: list[PronunciationOption] = []
    for form in raw_kana_forms:
        value = str(getattr(form, "text", "") or form).strip()
        if not value:
            continue
        restrictions = _text_values(getattr(form, "restr", []) or [])
        if restrictions and expression not in restrictions:
            continue
        if sense_readings and value not in sense_readings:
            continue
        if bool(getattr(form, "nokanji", False)) and expression != value:
            continue

        provenance: list[PronunciationProvenance] = []
        if restrictions:
            spellings = ", ".join(restrictions)
            provenance.append(
                PronunciationProvenance(
                    "spelling",
                    f"restriction:{'|'.join(restrictions)}",
                    f"Only with {spellings}",
                    f"Restricted to spelling: {spellings}",
                )
            )
        for info in _text_values(getattr(form, "info", []) or []):
            provenance.append(
                PronunciationProvenance(
                    "usage",
                    f"info:{info.casefold()}",
                    info,
                    info,
                )
            )
        options.append(PronunciationOption(value, tuple(provenance)))
    return merge_pronunciation_options(options)


def _text_values(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    return unique(
        str(getattr(value, "text", "") or value).strip()
        for value in values or []
        if str(getattr(value, "text", "") or value).strip()
    )


def display_pos(pos_values: list[str]) -> str:
    """Return a compact label for JMdict POS strings."""
    values = [str(value).casefold() for value in pos_values]
    if any("suru" in value for value in values) and any("noun" in value for value in values):
        return "Noun / Suru Verb"
    if any("ichidan verb" in value or "godan verb" in value or value == "suru verb" for value in values):
        return "Verb"
    if any("adjective (keiyoushi)" in value for value in values):
        return "I-adjective"
    if any("adjectival nouns" in value or "na-adjective" in value for value in values):
        return "Na-adjective"
    if any("adverb" in value for value in values):
        return "Adverb"
    if any("interjection" in value for value in values):
        return "Interjection"
    if any("expression" in value for value in values):
        return "Expression"
    if any("pronoun" in value for value in values):
        return "Pronoun"
    if any("noun" in value for value in values):
        return "Noun"
    if any("particle" in value for value in values):
        return "Particle"
    if any("prefix" in value for value in values):
        return "Prefix"
    if any("suffix" in value for value in values):
        return "Suffix"
    if any("counter" in value for value in values):
        return "Counter"
    if pos_values:
        return str(pos_values[0]).split("(", 1)[0].strip().capitalize()
    return "Unspecified"


def source_url(term: str) -> str:
    query = urllib.parse.quote(term, safe="")
    return f"https://jisho.org/search/{query}"
