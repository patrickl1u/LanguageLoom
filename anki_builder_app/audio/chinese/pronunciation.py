"""Quiet pronunciation preparation for background audio generation.

The interactive preparation remains part of retained Auto-Split evidence. Keep
its behavior through parity tests while background work emits no card content.
"""

from pypinyin import Style, lazy_pinyin

from anki_builder_app.languages.chinese import pinyin
from anki_builder_app.languages.chinese.script import to_simplified
from anki_builder_app.languages.chinese.text import contains_cjk


def prepare_word_tts_input(term: str, pronunciation: str) -> str:
    """Apply the normal tone hints without logging their input or output."""
    if not contains_cjk(term):
        return term
    simplified = to_simplified(term)
    if not pronunciation:
        return simplified
    syllables = pinyin.split_pinyin(pronunciation)
    characters = [char for char in simplified if "\u4e00" <= char <= "\u9fff"]
    if not syllables or len(syllables) != len(characters):
        return simplified
    guessed = lazy_pinyin(simplified, style=Style.TONE, tone_sandhi=True)
    if len(guessed) != len(characters):
        return simplified
    result = []
    index = 0
    for char in simplified:
        if "\u4e00" <= char <= "\u9fff":
            correct = pinyin.tone_mark_to_number(syllables[index])
            guess = pinyin.tone_mark_to_number(guessed[index])
            result.append(correct.upper() if correct != guess else char)
            index += 1
        else:
            result.append(char)
    return "".join(result)


def prepare_sentence_tts_input(sentence: str, term: str, pronunciation: str) -> str:
    """Apply the normal first-target pronunciation hint without diagnostics."""
    simplified = to_simplified(sentence)
    if not term or not pronunciation:
        return simplified
    simplified_term = to_simplified(term)
    prepared_term = prepare_word_tts_input(term, pronunciation)
    if prepared_term == simplified_term:
        return simplified
    if simplified_term in simplified:
        return simplified.replace(simplified_term, prepared_term, 1)
    return simplified.replace(term, prepared_term, 1)
