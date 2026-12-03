"""Generated Anki note schema and note-key helpers used by card builders."""

from dataclasses import dataclass, replace
import re

NOTE_KEY_SEPARATOR = "\u241f"

F_NOTE_KEY = 0
F_TRADITIONAL = 1
F_SIMPLIFIED = 2
F_POS = 3
F_PINYIN = 4
F_AUDIO = 5
F_EXAMPLE_FRAG = 6
F_EXAMPLE_FLAG = 7
F_EXAMPLE_SOURCE = 8
F_DEFINITION = 9
F_DEFINITION_FLAG = 10
F_DEFINITION_SOURCE = 11
F_CHAR_BREAKDOWN = 12
F_IMAGE = 13
F_SOURCE = 14
F_IMAGE_FRONT = 15
F_NOTES = 16
F_ALT_FORMS = 17
F_SENTENCE_AUDIO = 18

DEFAULT_REQUIRED_MODEL_FIELDS = [
    "NoteKey",
    "Traditional",
    "Simplified",
    "POS",
    "Pinyin",
    "Audio",
    "ExampleFrag",
    "ExampleFlag",
    "ExampleSource",
    "Definition",
    "DefinitionFlag",
    "DefinitionSource",
    "CharBreakdown",
    "Image",
    "Source",
    "ImageFront",
    "Notes",
    "AltForms",
    "SentenceAudio",
]


def _note_key_simplified_slot(trad: str, simp: str) -> str:
    trad_value = trad.strip()
    simp_value = simp.strip()
    return "" if trad_value and simp_value == trad_value else simp_value


@dataclass(frozen=True)
class NoteKeyParts:
    """A Chinese/legacy vocabulary key, including optional source and sense."""

    traditional: str
    simplified: str
    pos: str
    reading: str
    etymology: int = 0
    sense: int = 0

    def render(self) -> str:
        parts = [self.traditional, self.simplified, self.pos, self.reading]
        if self.etymology:
            parts.append(f"k{self.etymology}")
        if self.sense:
            parts.append(f"s{self.sense}")
        return NOTE_KEY_SEPARATOR.join(parts)


def parse_note_key(value: str) -> NoteKeyParts | None:
    """Parse only the supported legacy and Kaikki key shapes."""

    parts = [part.strip() for part in value.strip().split(NOTE_KEY_SEPARATOR)]
    if len(parts) < 4 or len(parts) > 6:
        return None
    suffix = parts[4:]
    etymology = sense = 0
    if suffix and re.fullmatch(r"k[1-9][0-9]*", suffix[0]):
        etymology = int(suffix.pop(0)[1:])
    if suffix and re.fullmatch(r"s[1-9][0-9]*", suffix[0]):
        sense = int(suffix.pop(0)[1:])
    if suffix:
        return None
    return NoteKeyParts(parts[0], parts[1], parts[2], parts[3], etymology, sense)


def note_key_etymology(value: str) -> int:
    parts = parse_note_key(value)
    return parts.etymology if parts else 0


def legacy_note_key(value: str) -> str:
    """Remove source identity for explicit legacy lookup, never equivalence."""

    parts = parse_note_key(value)
    return replace(parts, etymology=0).render() if parts else value


def replace_note_key_reading(value: str, reading: str) -> str:
    parts = parse_note_key(value)
    if parts is None:
        raise ValueError("cannot replace the reading of an unsupported note key")
    return replace(parts, reading=reading.strip()).render()


def build_note_key(
    trad: str, simp: str, pos_key: str, pinyin: str, *, etymology_number: int = 0,
) -> str:
    """Return the stable note identity key for generated Chinese cards."""
    if type(etymology_number) is not int or etymology_number < 0:
        raise ValueError("etymology number must be a nonnegative integer")
    return NoteKeyParts(
        trad.strip(), _note_key_simplified_slot(trad, simp), pos_key.strip(),
        pinyin.strip(), etymology_number,
    ).render()
