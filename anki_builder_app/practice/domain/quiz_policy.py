"""Pure quiz construction and grading policy for practice cards."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from .models import PracticeCard, QuizAttempt, QuizPrompt, QuizResult

_PUNCTUATION_RE = re.compile(r"[\sï¼Œã€‚ï¼ï¼Ÿã€,.!?;ï¼›:ï¼š\"'â€œâ€â€˜â€™ï¼ˆï¼‰()]")


def build_quiz_prompt(
    card: PracticeCard | None,
    candidate_cards: Iterable[PracticeCard],
) -> QuizPrompt | None:
    """Return a fill-in-the-blank prompt for one card, or None when unusable."""
    if card is None or not card.example_text:
        return None
    prompt_text = _blank_first_answer_form(card.example_text, card.answer_forms)
    if prompt_text == card.example_text:
        return None
    return QuizPrompt(
        card=card,
        prompt_text=prompt_text,
        answer_forms=card.answer_forms,
        choices=build_quiz_choices(card, candidate_cards),
    )


def grade_quiz_attempt(attempt: QuizAttempt) -> QuizResult:
    """Return whether a quiz answer matches an accepted card form."""
    normalized_answer = normalize_answer(_resolve_choice_answer(attempt.answer, attempt.prompt))
    expected_answers = tuple(normalize_answer(answer) for answer in attempt.prompt.answer_forms)
    return QuizResult(
        correct=normalized_answer in expected_answers,
        normalized_answer=normalized_answer,
        expected_answers=attempt.prompt.answer_forms,
        original_sentence=attempt.prompt.card.example_text,
        selected_choice=_selected_choice_label(attempt.answer, attempt.prompt),
    )


def build_quiz_choices(
    target_card: PracticeCard,
    candidate_cards: Iterable[PracticeCard],
    total: int = 4,
) -> tuple[str, ...]:
    """Return a stable word bank containing the target and distractors."""
    target = _choice_label(target_card)
    distractors: list[str] = []
    seen = {normalize_answer(target)}
    for card in candidate_cards:
        label = _choice_label(card)
        normalized = normalize_answer(label)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        distractors.append(label)
    selected = _stable_sample(distractors, seed=target_card.note_id, count=max(0, total - 1))
    choices = [target, *selected]
    return tuple(_stable_shuffle(choices, seed=_choice_seed(target_card)))


def normalize_answer(answer: str) -> str:
    """Return a punctuation-insensitive answer form."""
    return _PUNCTUATION_RE.sub("", answer).strip()


def _blank_first_answer_form(sentence: str, answer_forms: tuple[str, ...]) -> str:
    for answer in sorted(answer_forms, key=len, reverse=True):
        if answer and answer in sentence:
            return sentence.replace(answer, "____", 1)
    return sentence


def _choice_label(card: PracticeCard) -> str:
    return card.simplified or card.traditional


def _stable_sample(values: list[str], seed: int, count: int) -> list[str]:
    return sorted(
        values,
        key=lambda value: hashlib.sha1(f"{seed}:{value}".encode("utf-8")).hexdigest(),
    )[:count]


def _stable_shuffle(values: list[str], seed: str) -> list[str]:
    return sorted(
        values,
        key=lambda value: hashlib.sha1(f"{seed}:{value}".encode("utf-8")).hexdigest(),
    )


def _choice_seed(card: PracticeCard) -> str:
    return f"{card.note_id}:{card.example_text}"


def _resolve_choice_answer(answer: str, prompt: QuizPrompt) -> str:
    number = _answer_number(answer)
    if number is None:
        return answer
    index = number - 1
    if index < 0 or index >= len(prompt.choices):
        return answer
    return prompt.choices[index]


def _selected_choice_label(answer: str, prompt: QuizPrompt) -> str:
    number = _answer_number(answer)
    if number is None:
        return ""
    index = number - 1
    if index < 0 or index >= len(prompt.choices):
        return ""
    return prompt.choices[index]


def _answer_number(answer: str) -> int | None:
    match = re.fullmatch(r"(?i)(?:option\s*)?([1-4])(?:[.)ã€ï¼Ž]?)", answer.strip())
    return int(match.group(1)) if match else None
