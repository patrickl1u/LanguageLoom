"""Complete Japanese reading analysis and dictionary-verified spelling suggestions."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib.resources import files
import re
from typing import Protocol
import unicodedata

from anki_builder_app.languages.ja.analysis.furigana import FuriganaAlignment, FuriganaSegment
from anki_builder_app.languages.ja.analysis.morphology import JapaneseToken
from anki_builder_app.languages.ja.analysis.text import is_kana

HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af々〆〇]+")


@dataclass(frozen=True)
class ReadingSpan:
    start: int
    end: int
    text: str
    kana: str = ""
    romaji: str = ""
    segments: tuple[FuriganaSegment, ...] = ()


@dataclass(frozen=True)
class JapaneseSpellingSuggestion:
    original_text: str
    corrected_text: str
    original_form: str
    corrected_form: str
    kana: str
    romaji: str
    segments: tuple[FuriganaSegment, ...] = ()

    @property
    def display(self) -> str:
        reading = " · ".join(value for value in (self.kana, self.romaji) if value)
        return f"{self.corrected_form}（{reading}）"


@dataclass(frozen=True)
class JapaneseReadingAnalysis:
    text: str
    spans: tuple[ReadingSpan, ...] = ()
    unresolved: tuple[ReadingSpan, ...] = ()
    suggestion: JapaneseSpellingSuggestion | None = None
    unavailable: bool = False

    @property
    def display(self) -> str:
        # A partial annotation can look like a complete word reading. Keep the
        # original intact and identify the missing span separately instead.
        if self.unresolved or self.unavailable:
            return self.text
        output: list[str] = []
        for span in self.spans:
            reading = " · ".join(value for value in (span.kana, span.romaji) if value)
            output.append(f"{span.text}（{reading}）" if reading else span.text)
        return "".join(output) if output else self.text

    @property
    def guidance(self) -> str:
        if self.unavailable:
            return "Japanese readings are unavailable right now."
        if self.unresolved:
            # Bound UI guidance independently from the complete original text.
            values = list(dict.fromkeys(span.text for span in self.unresolved))
            shown = ", ".join(value[:32] + ("…" if len(value) > 32 else "") for value in values[:3])
            return f"Reading unavailable for: {shown}" + (" …" if len(values) > 3 else "") + "."
        if any(span.kana and not span.romaji for span in self.spans):
            return "Romaji is unavailable for part of this text."
        return ""


class JapaneseReadingDictionary(Protocol):
    def exact_readings(self, text: str) -> tuple[str, ...]:
        """Return all supported kana readings for the exact written form."""
        ...


class VariantCandidates(Protocol):
    def candidates(self, text: str) -> tuple[str, ...]:
        ...


class TextConverter(Protocol):
    def convert(self, text: str) -> str:
        ...


@dataclass(frozen=True)
class JapaneseVariantCandidates:
    """Use pinned OpenCC data only to propose forms for dictionary checking."""

    traditional: TextConverter

    def candidates(self, text: str) -> tuple[str, ...]:
        mapping = _japanese_variant_mapping()
        return tuple(dict.fromkeys((text.translate(mapping), self.traditional.convert(text).translate(mapping))))


@lru_cache(maxsize=1)
def _japanese_variant_mapping() -> dict[int, str]:
    mapping: dict[int, str] = {}
    data = files("opencc").joinpath("dictionary", "JPVariants.txt").read_text(encoding="utf-8")
    for line in data.splitlines():
        if not line or line.startswith("#"):
            continue
        source, target = line.split("\t", 1)
        # Ambiguous or phrase mappings are not character spelling evidence.
        if len(source) == len(target) == 1:
            mapping[ord(source)] = target
    return mapping


class _KakasiConverter(Protocol):
    def convert(self, text: str) -> Iterable[Mapping[str, object]]:
        ...


@lru_cache(maxsize=1)
def _kakasi() -> _KakasiConverter:
    import pykakasi

    return pykakasi.kakasi()


def romanize_kana(text: str) -> str:
    """Accept only a complete conversion of kana into Latin reading text."""
    if not is_kana(text):
        return ""
    converted = list(_kakasi().convert(text))
    if "".join(str(item.get("orig") or "") for item in converted) != text:
        return ""
    values = [str(item.get("hepburn") or "").strip() for item in converted]
    if not values or not all(values):
        return ""
    result = " ".join(values)
    if any(char.isalpha() and "LATIN" not in unicodedata.name(char, "") for char in result):
        return ""
    return result


@dataclass(frozen=True)
class JapaneseReadingService:
    dictionary: JapaneseReadingDictionary
    variants: VariantCandidates
    tokenize: Callable[[str], Sequence[JapaneseToken]]
    romanize: Callable[[str], str]
    alignment: FuriganaAlignment

    def analyze(self, text: str, *, suggest_correction: bool = False) -> JapaneseReadingAnalysis:
        value = text.strip()
        try:
            tokens = self.tokenize(value)
            # Refuse to hide dropped characters or attach readings to a different
            # surface, including supplementary-plane Han characters.
            if "".join(token.surface for token in tokens) != value:
                raise ValueError("tokenizer did not preserve source text")
        except Exception:
            return JapaneseReadingAnalysis(value, unavailable=True)
        spans: list[ReadingSpan] = []
        unresolved: list[ReadingSpan] = []
        offset = 0
        for token in tokens:
            kana = token.reading if not token.is_punctuation and is_kana(token.reading) else ""
            span = ReadingSpan(offset, offset + len(token.surface), token.surface, kana, self._romaji(kana), self._segments(token.surface, kana))
            spans.append(span)
            if HAN_RE.search(token.surface) and not kana:
                unresolved.append(span)
            offset = span.end
        analysis = JapaneseReadingAnalysis(value, tuple(spans), tuple(unresolved))
        if suggest_correction and unresolved:
            analysis = replace(analysis, suggestion=self._suggestion(analysis))
        return analysis

    def _segments(self, text: str, kana: str) -> tuple[FuriganaSegment, ...]:
        if not kana:
            return ()
        try:
            return self.alignment.segments(text, kana)
        except Exception:
            return ()

    def _romaji(self, kana: str) -> str:
        if not kana:
            return ""
        try:
            return self.romanize(kana)
        except Exception:
            return ""

    def _suggestion(self, analysis: JapaneseReadingAnalysis) -> JapaneseSpellingSuggestion | None:
        runs = [run for run in HAN_RE.finditer(analysis.text)
                if any(span.start < run.end() and span.end > run.start() for span in analysis.unresolved)]
        if len(runs) != 1 or len(runs[0].group()) > 32:
            return None
        run = runs[0]
        # A token extending beyond the Han run cannot be repaired by this
        # bounded spelling replacement.
        if any(span.start < run.start() or span.end > run.end() for span in analysis.unresolved):
            return None
        original = run.group()
        try:
            if self.dictionary.exact_readings(original):
                return None
            verified: dict[str, str] = {}
            for candidate in self.variants.candidates(original):
                if candidate == original or not HAN_RE.fullmatch(candidate) or len(candidate) > 32:
                    continue
                readings = set(self.dictionary.exact_readings(candidate))
                if len(readings) == 1 and is_kana(next(iter(readings))):
                    verified[candidate] = next(iter(readings))
            if len(verified) != 1:
                return None
            candidate, kana = next(iter(verified.items()))
            corrected = analysis.text[:run.start()] + candidate + analysis.text[run.end():]
            checked = self.analyze(corrected)
            if checked.unavailable or checked.unresolved:
                return None
            return JapaneseSpellingSuggestion(analysis.text, corrected, original, candidate, kana, self._romaji(kana), self._segments(candidate, kana))
        except Exception:
            # Dictionary/conversion outages must not turn successful translations
            # into errors or manufacture a proposed spelling.
            return None
