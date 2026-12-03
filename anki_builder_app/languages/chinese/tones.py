"""Chinese pronunciation helpers for TTS input and user overrides."""

from __future__ import annotations

import re

from pypinyin import Style, lazy_pinyin

from . import pinyin
from .script import to_simplified


TONE_NUMBER_SYLLABLE_RE = re.compile(r"^([A-Za-züÜvV:]+)([1-5])$")
PINYIN_LETTER_RE = re.compile(r"[A-Za-züÜvV:]")
LANGUAGE_TAG_RE = re.compile(r"\|[a-z]{2}:[^|]+\|", re.IGNORECASE)


def build_word_tts_input(trad: str, correct_pinyin: str) -> str:
    """Return Chinese text with tone-number pinyin hints where pypinyin disagrees."""
    simp = to_simplified(trad)
    if not correct_pinyin:
        return simp

    syllables = pinyin.split_pinyin(correct_pinyin)
    if not syllables:
        return simp

    simp_chars = [char for char in simp if "\u4e00" <= char <= "\u9fff"]
    if len(syllables) != len(simp_chars):
        return simp

    guessed = lazy_pinyin(simp, style=Style.TONE, tone_sandhi=True)
    if len(guessed) != len(simp_chars):
        return simp

    result: list[str] = []
    char_index = 0
    for char in simp:
        if "\u4e00" <= char <= "\u9fff":
            correct = pinyin.tone_mark_to_number(syllables[char_index])
            guess = pinyin.tone_mark_to_number(guessed[char_index])
            result.append(correct.upper() if correct != guess else char)
            char_index += 1
        else:
            result.append(char)

    tts_input = "".join(result)
    if tts_input != simp:
        print(f"  [chinese_tts] pinyin hint for {trad!r}: {simp!r} -> {tts_input!r}", flush=True)
    return tts_input


def build_sentence_tts_input(sentence: str, term: str, correct_pinyin: str) -> str:
    """Return simplified sentence text with a pronunciation hint for the target term."""
    sentence = to_simplified(sentence)
    if not term or not correct_pinyin:
        return sentence

    simp_term = to_simplified(term)
    term_tts = build_word_tts_input(term, correct_pinyin)
    if term_tts == simp_term:
        return sentence

    result = sentence
    if simp_term in result:
        result = result.replace(simp_term, term_tts, 1)
    elif term in result:
        result = result.replace(term, term_tts, 1)

    if result != sentence:
        print(f"  [chinese_tts] sentence pinyin hint: {simp_term!r} -> {term_tts!r}", flush=True)
    return result


def tone_number_input_to_tts_input(pinyin_str: str) -> str:
    """Return uppercase no-space TTS input for pure tone-number pinyin."""
    normalized = re.sub(r"(\d)([A-Za-züÜvV:])", r"\1 \2", pinyin_str.strip())
    syllables = normalized.split()
    if not syllables:
        return ""

    converted: list[str] = []
    for syllable in syllables:
        match = TONE_NUMBER_SYLLABLE_RE.match(syllable)
        if not match:
            return ""
        base, tone = match.groups()
        converted.append(base.replace("ü", "v").replace("Ü", "v").replace(":", "").lower() + tone)
    return "".join(converted).upper()


def edit_audio_input_to_tts_input(value: str) -> str:
    """Return TTS input for mixed Chinese characters and tone-number pinyin."""
    normalized = re.sub(r"(\d)([A-Za-züÜvV:])", r"\1 \2", value.strip())
    pieces: list[str] = []
    index = 0
    while index < len(normalized):
        char = normalized[index]
        if char.isspace():
            index += 1
            continue
        if "\u4e00" <= char <= "\u9fff":
            pieces.append(char)
            index += 1
            continue
        if PINYIN_LETTER_RE.match(char):
            match = re.match(r"[A-Za-züÜvV:]+[1-5]", normalized[index:])
            if not match:
                return ""
            syllable = match.group(0)
            syllable_match = TONE_NUMBER_SYLLABLE_RE.match(syllable)
            if not syllable_match:
                return ""
            base, tone = syllable_match.groups()
            normalized_base = base.replace("ü", "v").replace("Ü", "v").replace(":", "").lower()
            pieces.append(f"{normalized_base}{tone}".upper())
            index += len(syllable)
            continue
        return ""
    return "".join(pieces)


def sentence_pronunciation_to_tts_input(value: str) -> str:
    """Return permissive sentence TTS input, preserving language tags and punctuation."""
    normalized = re.sub(r"(\d)([A-Za-züÜvV:])", r"\1 \2", value.strip())
    if not normalized:
        return ""

    pieces: list[str] = []
    index = 0
    while index < len(normalized):
        language_match = LANGUAGE_TAG_RE.match(normalized, index)
        if language_match:
            pieces.append(language_match.group(0))
            index = language_match.end()
            continue

        pinyin_match = re.match(r"[A-Za-züÜvV:]+[1-5]", normalized[index:])
        if pinyin_match:
            syllable = pinyin_match.group(0)
            syllable_match = TONE_NUMBER_SYLLABLE_RE.match(syllable)
            if syllable_match:
                base, tone = syllable_match.groups()
                normalized_base = base.replace("ü", "v").replace("Ü", "v").replace(":", "").lower()
                pieces.append(f"{normalized_base}{tone}".upper())
                index += len(syllable)
                continue

        char = normalized[index]
        if char.isspace():
            index += 1
            continue
        pieces.append(char)
        index += 1

    return "".join(pieces).strip()


def pinyin_update_for_audio_input(value: str) -> dict[str, str]:
    """Return Anki pinyin-field updates when input is pure tone-number pinyin."""
    if not tone_number_input_to_tts_input(value):
        return {}
    return {"Pinyin": pinyin.tone_numbers_to_marks(value)}

