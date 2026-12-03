"""Read-only, process-owned Mandarin word pronunciation search."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import log1p
import re
import threading

from pypinyin import Style, lazy_pinyin
from pypinyin.contrib.tone_convert import to_tone

from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.entries import (
    entry_pronunciation_options,
    extract_all_definitions,
)
from anki_builder_app.content.dictionaries.kaikki import ChineseKaikkiSource
from anki_builder_app.deck_content.positioning import WordFrequencyLookupRepository
from anki_builder_app.languages import PronunciationOption
from anki_builder_app.languages.chinese.script import to_simplified, to_traditional
from anki_builder_app.languages.chinese.phonetics import (
    Reading,
    SoundDifference,
    parse_pinyin,
    sound_distance,
)


@dataclass(frozen=True, slots=True)
class SoundWord:
    traditional: str
    simplified: str
    pinyin: str
    definitions: tuple[str, ...]
    source: str = "CC-CEDICT"
    aliases: tuple[str, ...] = ()

    @property
    def restricted(self) -> bool:
        return bool(self.definitions) and all(_restricted(d) for d in self.definitions)


@dataclass(frozen=True, slots=True)
class SoundQuery:
    pronunciation: PronunciationOption
    reading: Reading
    source: str


@dataclass(frozen=True, slots=True)
class SoundCandidate:
    word: SoundWord
    reading: Reading
    distance: int
    rank_cost: float
    query: SoundQuery
    differences: tuple[SoundDifference, ...]
    sources: tuple[str, ...]

    @property
    def exact(self) -> bool:
        return self.distance == 0


@dataclass(frozen=True, slots=True)
class SoundSearchResult:
    candidates: tuple[SoundCandidate, ...] = ()
    message: str = ""
    frequency_unavailable: bool = False
    query: SoundQuery | None = None

    @property
    def suggestions(self) -> tuple[SoundCandidate, ...]:
        """Reserve room for both match kinds, never pad with weaker matches."""
        unique: dict[str, SoundCandidate] = {}
        # Prefer ordinary usage when choosing a word's representative reading.
        # Do not discard the other readings from the complete search result.
        for candidate in sorted(
            self.candidates, key=lambda c: (c.word.restricted, *_rank_key(c))
        ):
            unique.setdefault(candidate.word.simplified, candidate)
        ranked = sorted(unique.values(), key=_rank_key)
        exact = [c for c in ranked if c.exact]
        near = [c for c in ranked if not c.exact]
        selected = exact[:3] + near[:2]
        selected += (exact[3:] + near[2:])[: 5 - len(selected)]
        return tuple(sorted(selected, key=_rank_key))


class MandarinSoundIndex:
    """Index attested whole-word readings; never multiply character readings."""

    def __init__(self, source: CedictSource) -> None:
        self.source = source
        self._lock = threading.Lock()
        self._groups: dict[int, dict[Reading, tuple[SoundWord, ...]]] | None = None

    def groups(self, syllables: int) -> dict[Reading, tuple[SoundWord, ...]]:
        with self._lock:
            if self._groups is None:
                groups: dict[Reading, dict[tuple[str, str], SoundWord]] = {}
                seen = set()
                for records in self.source.load().values():
                    for record in records:
                        key = (
                            record["trad"],
                            record["simp"],
                            record["pinyin"],
                            tuple(record["glosses"]),
                        )
                        if key in seen:
                            continue
                        seen.add(key)
                        # Non-Han mixed abbreviations are not Mandarin word suggestions.
                        if not all(
                            "\u3400" <= c <= "\u9fff"
                            or "\U00020000" <= c <= "\U000323af"
                            for c in record["trad"]
                        ):
                            continue
                        for pinyin, source in _record_readings(record):
                            try:
                                reading = parse_pinyin(pinyin, omitted_tone=5)
                            except ValueError:
                                continue
                            words = groups.setdefault(reading, {})
                            word_key = (record["trad"], record["simp"])
                            previous = words.get(word_key)
                            definitions = tuple(
                                dict.fromkeys(
                                    (previous.definitions if previous else ())
                                    + tuple(record["glosses"])
                                )
                            )
                            words[word_key] = SoundWord(
                                record["trad"],
                                record["simp"],
                                " ".join(
                                    to_tone(s.replace("u:", "v"))
                                    for s in re.split(
                                        r"[\s'’\-]+",
                                        re.sub(
                                            r"([0-5])", r"\1 ", pinyin.lower()
                                        ).strip(),
                                    )
                                ),
                                definitions,
                                source if previous is None else previous.source,
                            )
                self._groups = {size: {} for size in range(1, 5)}
                for reading, words in groups.items():
                    self._groups[len(reading)][reading] = _canonical_words(
                        tuple(words.values()), reading
                    )
            return self._groups.get(syllables, {})


class MandarinSoundSearch:
    """Strict sound eligibility with reading-specific usage and public frequency."""

    def __init__(
        self,
        index: MandarinSoundIndex,
        frequencies: WordFrequencyLookupRepository,
        kaikki: ChineseKaikkiSource,
    ) -> None:
        self.index = index
        self.frequencies = frequencies
        self.kaikki = kaikki

    def resolve_query(
        self,
        term: str,
        *,
        entries: tuple[dict, ...],
        preferred: str = "",
    ) -> SoundQuery | None:
        """One attested citation reading, otherwise explicitly labeled inference.

        Preview fallbacks can contain generated sandhi readings with dictionary
        labels. Verify preference against raw dictionary evidence, not that label.
        """
        resolved = []
        for source in ("Kaikki", "CC-CEDICT"):
            options = (
                [option for entry in entries for option in _standard_options(entry)]
                if source == "Kaikki"
                else [
                    PronunciationOption(record["pinyin"])
                    for record in self.index.source.records(term)
                ]
            )
            for option in options:
                try:
                    resolved.append(
                        SoundQuery(
                            option, parse_pinyin(option.value, omitted_tone=5), source
                        )
                    )
                except ValueError:
                    continue
            if resolved:
                break
        if resolved:
            try:
                preferred_reading = parse_pinyin(preferred, omitted_tone=5)
            except ValueError:
                preferred_reading = ()
            return next(
                (q for q in resolved if q.reading == preferred_reading), resolved[0]
            )
        if not _han_term(term):
            return None
        value = " ".join(
            lazy_pinyin(term, style=Style.TONE, tone_sandhi=False, v_to_u=True)
        )
        try:
            reading = parse_pinyin(value, omitted_tone=5)
        except ValueError:
            return None
        return SoundQuery(
            PronunciationOption(value),
            reading,
            "Inferred citation reading",
        )

    def search(
        self,
        term: str,
        *,
        query: SoundQuery | None,
        entries: tuple[dict, ...] = (),
    ) -> SoundSearchResult:
        result = self.local(term, query=query)
        for target in self.homophone_targets(entries, query):
            result = self.enrich_target(result, term=term, target=target)
        return self.rank(result)

    def local(self, term: str, *, query: SoundQuery | None) -> SoundSearchResult:
        """Collect local evidence without Kaikki or corpus requests."""
        if query is None or any(s.tone is None for s in query.reading):
            return SoundSearchResult(
                message="No reliable citation pronunciation is available. Use Lookup Definition or Custom Definition."
            )
        candidates = []
        for reading, words in self.index.groups(len(query.reading)).items():
            distance = sound_distance(query.reading, reading)
            if distance is None:
                continue
            for word in words:
                if (
                    not word.definitions
                    or term in (word.traditional, word.simplified, *word.aliases)
                    or to_simplified(term) == word.simplified
                ):
                    continue
                candidates.append(
                    SoundCandidate(
                        word,
                        reading,
                        distance[0],
                        float(distance[0]),
                        query,
                        distance[1],
                        (word.source,),
                    )
                )
        return _result(tuple(candidates), query=query)

    def homophone_targets(
        self, entries: tuple[dict, ...], query: SoundQuery | None
    ) -> tuple[str, ...]:
        return _homophone_targets(entries, query)[:5] if query else ()

    def enrich_target(
        self, result: SoundSearchResult, *, term: str, target: str
    ) -> SoundSearchResult:
        """One direct target, allowing the caller to cancel between requests."""
        query = result.query
        if query is None or to_simplified(target) == to_simplified(term):
            return result
        for word in self.index.groups(len(query.reading)).get(query.reading, ()):
            spellings = (word.traditional, word.simplified, *word.aliases)
            if target in spellings and (
                term in spellings or to_simplified(term) == word.simplified
            ):
                return result
        candidates = list(result.candidates)
        for i, candidate in enumerate(candidates):
            if candidate.exact and target in (
                candidate.word.traditional,
                candidate.word.simplified,
                *candidate.word.aliases,
            ):
                candidates[i] = replace(
                    candidate,
                    sources=tuple(
                        dict.fromkeys((*candidate.sources, "Kaikki homophone"))
                    ),
                )
                return _result(tuple(candidates), query=query)
        for entry in self.kaikki.fetch_entries(target):
            if to_simplified(str(entry.get("word", ""))) != to_simplified(target):
                continue
            definitions = _kaikki_definitions(entry)
            for option in _standard_options(entry):
                if (
                    not definitions
                    or _reading(option) != query.reading
                    or not _compatible_registers(query.pronunciation, option)
                ):
                    continue
                word = SoundWord(
                    to_traditional(target),
                    to_simplified(target),
                    option.value,
                    definitions,
                    "Kaikki",
                )
                existing = next(
                    (
                        i
                        for i, c in enumerate(candidates)
                        if c.word.simplified == word.simplified
                        and c.reading == query.reading
                    ),
                    None,
                )
                if existing is None:
                    candidates.append(
                        SoundCandidate(
                            word,
                            query.reading,
                            0,
                            0.0,
                            query,
                            (),
                            ("Kaikki homophone",),
                        )
                    )
                else:
                    previous = candidates[existing]
                    candidates[existing] = replace(
                        previous,
                        word=_merge_words(previous.word, word),
                        sources=tuple(
                            dict.fromkeys((*previous.sources, "Kaikki homophone"))
                        ),
                    )
        return _result(tuple(candidates), query=query)

    def rank(self, result: SoundSearchResult) -> SoundSearchResult:
        """Apply one consistent frequency snapshot to all attested readings."""
        if not result.candidates:
            return result
        terms = sorted(
            {
                t
                for c in result.candidates
                for t in (c.word.traditional, c.word.simplified, *c.word.aliases)
            }
        )
        counts: dict[str, int] = {}
        unavailable = False
        for offset in range(0, len(terms), 10_000):
            lookup = self.frequencies.frequencies(terms[offset : offset + 10_000])
            if lookup.unavailable_reason:
                unavailable = True
                counts = {}
                break
            counts.update(lookup.counts)

        def frequency(word: SoundWord) -> int:
            return max(
                0,
                *(
                    counts.get(t, 0)
                    for t in (word.traditional, word.simplified, *word.aliases)
                ),
            )

        normalizer = max(
            (log1p(frequency(c.word)) for c in result.candidates), default=0.0
        )
        ranked = sorted(
            (
                replace(
                    c,
                    rank_cost=c.distance
                    - (
                        2.0 * log1p(frequency(c.word)) / normalizer if normalizer else 0
                    ),
                )
                for c in result.candidates
            ),
            key=_rank_key,
        )
        return replace(
            result, candidates=tuple(ranked), frequency_unavailable=unavailable
        )


def _rank_key(
    candidate: SoundCandidate,
) -> tuple[bool, bool, float, int, str, str, str]:
    return (
        not candidate.exact,
        candidate.word.restricted,
        candidate.rank_cost,
        candidate.distance,
        candidate.word.pinyin,
        candidate.word.traditional,
        candidate.word.simplified,
    )


def _result(
    candidates: tuple[SoundCandidate, ...], *, query: SoundQuery
) -> SoundSearchResult:
    return SoundSearchResult(
        tuple(sorted(candidates, key=_rank_key)),
        query=query,
        message=""
        if candidates
        else "No strong pronunciation matches found. Use Lookup Definition or Custom Definition.",
    )


_VARIANT = re.compile(
    r"^(?:(?:old|archaic) )?variant of ([^\s|\[]+)(?:\|([^\s\[]+))?\[([^\]]+)\]$", re.I
)
_RESTRICTED = re.compile(
    r"^(?:\((?:archaic|old|obsolete|surname|given-name|rare|radical)\)|"
    r"surname\s+\S|given name\s+\S|used (?:only )?in names\b|Kangxi radical\b)|"
    r"\bradical\s+[\u3400-\u9fff]",
    re.I,
)


def _restricted(definition: str) -> bool:
    return bool(_VARIANT.fullmatch(definition) or _RESTRICTED.search(definition))


def _kaikki_definitions(entry: dict) -> tuple[str, ...]:
    definitions = []
    for sense in entry.get("senses", []):
        labels = sorted(
            set(sense.get("tags", ()))
            & {"archaic", "obsolete", "rare", "surname", "given-name", "radical"}
        )
        for definition in extract_all_definitions({**entry, "senses": [sense]}):
            definitions.append(f"({labels[0]}) {definition}" if labels else definition)
    return tuple(dict.fromkeys(definitions))


def _merge_words(primary: SoundWord, other: SoundWord) -> SoundWord:
    definitions = tuple(dict.fromkeys((*primary.definitions, *other.definitions)))
    substantive = tuple(d for d in definitions if not _VARIANT.fullmatch(d))
    return replace(
        primary,
        definitions=substantive or definitions,
        aliases=tuple(
            sorted(
                set(
                    (
                        primary.traditional,
                        primary.simplified,
                        *primary.aliases,
                        other.traditional,
                        other.simplified,
                        *other.aliases,
                    )
                )
            )
        ),
    )


def _canonical_words(
    words: tuple[SoundWord, ...], reading: Reading
) -> tuple[SoundWord, ...]:
    """Use source spellings and explicit, same-reading aliases, never synonyms."""
    grouped: dict[str, SoundWord] = {}
    for word in sorted(words, key=lambda w: (w.restricted, w.traditional)):
        previous = grouped.get(word.simplified)
        grouped[word.simplified] = _merge_words(previous, word) if previous else word
    spellings: dict[str, set[str]] = {}
    for key, word in grouped.items():
        for spelling in (word.traditional, word.simplified, *word.aliases):
            spellings.setdefault(spelling, set()).add(key)
    edges: dict[str, str] = {}
    alias_only: set[str] = set()
    for key, word in grouped.items():
        links = [_VARIANT.fullmatch(d) for d in word.definitions]
        if not links or not all(links):
            continue
        alias_only.add(key)
        targets: set[str] = set()
        valid = True
        for link in links:
            assert link is not None
            try:
                same = parse_pinyin(link[3], omitted_tone=5) == reading
            except ValueError:
                same = False
            found = spellings.get(link[1], set())
            if link[2]:
                found = found & spellings.get(link[2], set())
            if not same or len(found) != 1:
                valid = False
                break
            targets.update(found)
        if valid and len(targets) == 1:
            edges[key] = next(iter(targets))
    canonical: dict[str, SoundWord] = {}
    for key, word in grouped.items():
        target = key
        visited: set[str] = set()
        while target in edges and target not in visited:
            visited.add(target)
            target = edges[target]
        if target in visited or target in alias_only:
            target = key
        primary = canonical.get(target, grouped[target])
        canonical[target] = _merge_words(primary, word)
    return tuple(canonical.values())


def _han_term(term: str) -> bool:
    return 1 <= len(term) <= 4 and all(
        "\u3400" <= c <= "\u9fff" or "\U00020000" <= c <= "\U000323af" for c in term
    )


def _standard_options(entry: dict) -> tuple[PronunciationOption, ...]:
    if entry.get("lang_code") != "zh":
        return ()
    return tuple(
        option
        for option in entry_pronunciation_options(entry)
        if any(p.key in {"standard", "putonghua", "guoyu"} for p in option.provenance)
    )


def _reading(option: PronunciationOption) -> Reading:
    try:
        return parse_pinyin(option.value, omitted_tone=5)
    except ValueError:
        return ()


def _compatible_registers(a: PronunciationOption, b: PronunciationOption) -> bool:
    left = {p.key for p in a.provenance} & {"guoyu", "putonghua"}
    right = {p.key for p in b.provenance} & {"guoyu", "putonghua"}
    return not left or not right or bool(left & right)


def _homophone_targets(entries: tuple[dict, ...], query: SoundQuery) -> tuple[str, ...]:
    targets: dict[str, str] = {}
    for entry in entries:
        if not any(
            _reading(o) == query.reading
            and _compatible_registers(query.pronunciation, o)
            for o in _standard_options(entry)
        ):
            continue
        for sound in entry.get("sounds", []):
            tags = set(sound.get("tags", []))
            target = sound.get("homophone", "")
            if not isinstance(target, str) or not _han_term(target):
                continue
            if "Mandarin" not in tags or not tags & {"Standard", "Standard-Chinese"}:
                continue
            if tags & {"Cantonese", "Hakka", "Min-Nan", "Wu", "Jin", "Gan", "Xiang"}:
                continue
            if to_simplified(target) != to_simplified(str(entry.get("word", ""))):
                targets.setdefault(to_simplified(target), target)
    return tuple(targets.values())


def _record_readings(record: dict) -> tuple[tuple[str, str], ...]:
    """Keep explicit Taiwan citation readings, not bracketed cross-references.

    CC-CEDICT's Taiwan label is not itself an attestation of a normative Guoyu
    reading. Keep that narrower label instead of inferring a standard.
    """

    readings = [(record["pinyin"], "CC-CEDICT")]
    for gloss in record["glosses"]:
        match = re.fullmatch(r"Taiwan pr\. \[([^\]]+)\]", gloss)
        if match:
            readings.append((match.group(1), "CC-CEDICT · Taiwan pronunciation"))
    return tuple(readings)
