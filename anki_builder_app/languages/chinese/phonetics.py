"""Bounded citation-pinyin parsing for sound search, independent of TTS sandhi."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata

from py_pinyin_split import PinyinTokenizer
from pypinyin.contrib.tone_convert import to_finals, to_initials


@dataclass(frozen=True, slots=True)
class MandarinSyllable:
    initial: str
    final: str
    tone: int | None


Reading = tuple[MandarinSyllable, ...]
_SYLLABLES = frozenset(PinyinTokenizer.STANDARD_SYLLABLES) - {"r"}
_TONES = {"\u0304": 1, "\u0301": 2, "\u030c": 3, "\u0300": 4}


@lru_cache(maxsize=4096)
def _syllable(value: str, omitted_tone: int | None) -> MandarinSyllable | None:
    tones = []
    letters = []
    for char in unicodedata.normalize("NFD", value):
        if char in _TONES:
            tones.append(_TONES[char])
        elif char in "012345":
            tones.append(5 if char == "0" else int(char))
        else:
            letters.append(char)
    if len(tones) > 1:
        return None
    base = unicodedata.normalize("NFC", "".join(letters)).replace("v", "ü")
    # Accept explicit forms as well as the conventional contracted spellings.
    for expanded, contracted in (("iou", "iu"), ("uei", "ui"), ("uen", "un")):
        if base.endswith(expanded) and len(base) > len(expanded):
            base = base[: -len(expanded)] + contracted
    if base.startswith(("j", "q", "x")):
        base = base.replace("ü", "u")
    if base not in _SYLLABLES:
        return None
    initial = to_initials(base, strict=True)
    final = to_finals(base, strict=True, v_to_u=True)
    # Pinyin i represents three different vowels; never conflate them silently.
    if base in {"zhi", "chi", "shi", "ri"}:
        final = "i-retroflex"
    elif base in {"zi", "ci", "si"}:
        final = "i-dental"
    return MandarinSyllable(initial, final, tones[0] if tones else omitted_tone)


def parse_pinyin(value: str, *, omitted_tone: int | None = None) -> Reading:
    """Parse 1–4 syllables; omitted user tones are unknown, not neutral (5).

    Spaces, apostrophes and hyphens fix boundaries. Otherwise prefer the fewest
    syllables and reject ambiguous ties. Numbered syllables end at their digit.
    Input is bounded before segmentation, including malformed dictionary rows.
    """

    value = unicodedata.normalize("NFC", value.strip().lower()).replace("u:", "ü")
    if (
        not value
        or len(value) > 64
        or not re.fullmatch(r"[a-züêāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜńňǹḿ0-5\s'’\-]+", value)
    ):
        raise ValueError("Use pinyin for 1–4 syllables, such as zhou1 or zhōu.")
    value = re.sub(r"([0-5])", r"\1 ", value)
    result: Reading = ()
    for part in re.split(r"[\s'’\-]+", value.strip()):
        if len(result) >= 4:
            raise ValueError("Similar sounds supports 1–4 syllables.")
        syllable = _syllable(part, omitted_tone)
        if syllable is not None:
            result += (syllable,)
            continue

        @lru_cache(maxsize=None)
        def split(start: int, remaining: int, part: str = part) -> tuple[Reading, ...]:
            if start == len(part):
                return ((),)
            if not remaining:
                return ()
            possibilities: list[Reading] = []
            for end in range(start + 1, min(len(part), start + 9) + 1):
                syllable = _syllable(part[start:end], omitted_tone)
                if syllable is not None:
                    possibilities.extend(
                        (syllable,) + rest for rest in split(end, remaining - 1)
                    )
            if not possibilities:
                return ()
            shortest = min(map(len, possibilities))
            return tuple(dict.fromkeys(p for p in possibilities if len(p) == shortest))

        choices = split(0, 4 - len(result))
        if len(choices) != 1:
            raise ValueError(
                "Pinyin is invalid or ambiguous; separate 1–4 syllables with spaces."
            )
        result += choices[0]
    if not 1 <= len(result) <= 4:
        raise ValueError("Similar sounds supports 1–4 syllables.")
    return result


# A conservative, language-neutral chart of contrast families, not fitted
# perception probabilities. These rules apply to all attested words; do not
# chain them or infer eligibility merely from a small feature distance.
# Sources and listener/context limitations: mandarin-sound-suggestions.md.
_INITIAL_CONTRASTS = {
    frozenset(pair): family
    for family, pairs in (
        (
            "aspiration",
            (("b", "p"), ("d", "t"), ("g", "k"), ("j", "q"), ("zh", "ch"), ("z", "c")),
        ),
        ("dental/retroflex", (("z", "zh"), ("c", "ch"), ("s", "sh"))),
        ("nasals/liquids", (("m", "n"), ("n", "l"), ("l", "r"))),
        ("stop place", (("b", "d"), ("d", "g"), ("p", "t"), ("t", "k"))),
        (
            "affricate/fricative",
            (
                ("z", "s"),
                ("c", "s"),
                ("zh", "sh"),
                ("ch", "sh"),
                ("j", "x"),
                ("q", "x"),
            ),
        ),
        ("labial stop/fricative", (("b", "f"),)),
    )
    for pair in pairs
}

# Broad phonological height (high/mid/low), backness (front/central/back),
# rounding. Contextual vowel allophones are not independent differences:
# e.g. ian/iang retain the same underlying nucleus when comparing nasal place.
_VOWEL_FEATURES = {
    "i": (0, 0, 0),
    "ü": (0, 0, 1),
    "u": (0, 2, 1),
    "e": (1, 2, 0),
    "o": (1, 2, 1),
    "ê": (1, 0, 0),
    "a": (2, 1, 0),
}


@lru_cache(maxsize=128)
def _final_parts(final: str) -> tuple[str, str, str]:
    """Medial, nucleus/trajectory, ending from normalized full pinyin finals."""
    ending = ""
    for suffix in ("ng", "n"):
        if final.endswith(suffix):
            final, ending = final[: -len(suffix)], suffix
            break
    medial = ""
    if len(final) > 1 and final[0] in "iuü" and not final.startswith("i-"):
        medial, final = final[0], final[1:]
    if medial in ("i", "ü") and final == "e":
        final = "ê"
    return medial, final, ending


@lru_cache(maxsize=2048)
def _final_contrast(left: str, right: str) -> bool:
    a, b = _final_parts(left), _final_parts(right)
    changes = [i for i in range(3) if a[i] != b[i]]
    if len(changes) != 1:
        return False
    part = changes[0]
    x, y = a[part], b[part]
    if part == 2:
        return {x, y} == {"n", "ng"}
    if part == 0 and (not x or not y):
        return (x or y) in {"i", "u", "ü"}
    if {x, y} <= {"i", "u", "ü"}:
        # One feature category, not numeric backness steps: i/ü and u/ü have
        # equal cost. There is no English-learner prior in this baseline.
        return (
            sum(
                p != q
                for p, q in zip(_VOWEL_FEATURES[x], _VOWEL_FEATURES[y], strict=True)
            )
            == 1
        )
    return False


@dataclass(frozen=True, slots=True)
class SoundDifference:
    syllable: int
    component: str
    heard: str
    candidate: str


def sound_distance(
    heard: Reading,
    candidate: Reading,
) -> tuple[int, tuple[SoundDifference, ...]] | None:
    """At most one chart contrast and one known citation-tone mismatch."""

    if not 1 <= len(heard) <= 4 or len(heard) != len(candidate):
        return None
    segmental = tone_cost = 0
    differences = []
    for index, (left, right) in enumerate(zip(heard, candidate, strict=True), start=1):
        if left.tone is None or right.tone is None:
            return None
        for component in ("initial", "final"):
            a, b = getattr(left, component), getattr(right, component)
            if a != b:
                # The apical vowel difference follows this onset contrast; do
                # not charge twice for zi/zhi (unlike unrelated i in ji).
                apical = (
                    component == "final"
                    and {a, b} == {"i-retroflex", "i-dental"}
                    and _INITIAL_CONTRASTS.get(frozenset((left.initial, right.initial)))
                    == "dental/retroflex"
                )
                if not apical:
                    permitted = (
                        frozenset((a, b)) in _INITIAL_CONTRASTS
                        if component == "initial"
                        else _final_contrast(a, b)
                    )
                    segmental += 1
                    if not permitted or segmental > 1:
                        return None
                differences.append(SoundDifference(index, component, a, b))
        if left.tone != right.tone:
            tone_cost += 1
            if tone_cost > 1:
                return None
            differences.append(
                SoundDifference(index, "tone", str(left.tone), str(right.tone))
            )
    return segmental + tone_cost, tuple(differences)
