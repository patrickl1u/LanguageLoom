"""Discord presentation payloads and text helpers for practice exercises."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

import re

from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    PracticePlan,
    QuizPrompt,
    QuizResult,
    ReadingDrill,
    ReadingGrade,
    WeakPracticeCard,
    WritingDrill,
    WritingGrade,
)
from anki_builder_app.practice.interfaces.discord.text import (
    CHINESE_PRACTICE_TEXT,
    PracticeTextPack,
)

PRACTICE_BLUE = 0x2F80ED
PRACTICE_GREEN = 0x2E7D32
PRACTICE_YELLOW = 0xD9A441
PRACTICE_RED = 0xC0392B
PRACTICE_GRAY = 0x586069


def practice_help_text(*, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> str:
    """Return the public help text for /practice."""
    return _text(text).s("practice_help")


def practice_menu_payload(*, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return the interactive practice menu payload."""
    text = _text(text)
    return _payload(
        text.s("practice_menu_title"),
        text.s("practice_menu_description"),
        fields=(
            DiscordEmbedFieldSpec(
                text.s("practice_menu_recall_name"),
                text.s("practice_menu_recall_value"),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("practice_menu_reading_name"),
                text.s("practice_menu_reading_value"),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("practice_menu_output_name"),
                text.s("practice_menu_output_value"),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("practice_menu_options_name"),
                text.s("practice_menu_options_value"),
                inline=False,
            ),
        ),
        display=display,
    )


def status_payload(title: str, message: str, *, color: int = PRACTICE_BLUE, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return a small status embed."""
    return _payload(title, message, color=color, display=display)


def error_payload(title: str, message: str, *, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return a small error embed."""
    return _payload(title, message, color=PRACTICE_RED, display=display)


def empty_state_payload(
    title: str,
    reason: str,
    suggestion: str,
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return a helpful empty-state embed."""
    text = _text(text)
    return _payload(
        title,
        reason,
        fields=(
            DiscordEmbedFieldSpec(text.s("empty_field_try"), suggestion, inline=False),
        ),
        color=PRACTICE_GRAY,
        display=display,
    )


def drill_summary_payload(
    correct_count: int,
    total: int,
    missed_words: list[str],
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return a compact quiz sequence summary payload."""
    text = _text(text)
    fields: list[DiscordEmbedFieldSpec] = [
        DiscordEmbedFieldSpec(text.s("drill_summary_rate"), f"`{correct_count}/{total}`", inline=True),
    ]
    if missed_words:
        fields.append(DiscordEmbedFieldSpec(text.s("drill_summary_missed"), ", ".join(missed_words), inline=False))
    return _payload(text.s("drill_summary_title"), "", fields=tuple(fields), color=PRACTICE_GREEN, display=display)


def daily_plan_payload(plan: PracticePlan, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return the daily practice plan as an embed payload."""
    text = _text(text)
    recommendations = "\n".join(
        f"{index}. {item}"
        for index, item in enumerate(
            text.daily_plan_recommendations(
                due_count=plan.due_count,
                missed_count=plan.missed_count,
                weak_count=plan.weak_count,
            ),
            start=1,
        )
    )
    return _payload(
        text.s("daily_plan_title"),
        text.daily_plan_reason(
            due_count=plan.due_count,
            missed_count=plan.missed_count,
            weak_count=plan.weak_count,
        ),
        fields=(
            DiscordEmbedFieldSpec(
                text.s("daily_plan_summary_field"),
                text.s(
                    "daily_plan_summary_value",
                    due_count=plan.due_count,
                    missed_count=plan.missed_count,
                    weak_count=plan.weak_count,
                ),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("daily_plan_recommendations_field"),
                recommendations or text.s("daily_plan_empty"),
                inline=False,
            ),
        ),
        color=PRACTICE_BLUE,
        display=display,
    )


def card_list_payload(
    title: str,
    cards: list[PracticeCard],
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return a card list embed payload."""
    text = _text(text)
    if not cards:
        return status_payload(title, text.s("generic_no_cards"), color=PRACTICE_GRAY, display=display)
    fields = tuple(
        DiscordEmbedFieldSpec(
            f"{index}. {display.word(card.traditional, card.simplified, paired=False) if display is not None else card.traditional or card.simplified}",
            _card_list_value(card, text=text, display=display),
            inline=False,
        )
        for index, card in enumerate(cards[:10], start=1)
    )
    footer = text.s("card_showing_first_ten") if len(cards) > 10 else ""
    return _payload(title, "", fields=fields, footer=footer, display=display)


def weak_cards_payload(
    weak_cards: list[WeakPracticeCard],
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return weak-card rankings as an embed payload."""
    text = _text(text)
    if not weak_cards:
        return status_payload(text.s("weak_cards_title"), text.s("empty_weak_reason"), color=PRACTICE_GRAY, display=display)
    fields = tuple(
        DiscordEmbedFieldSpec(
            f"{index}. {(display.word(item.card.traditional, item.card.simplified, paired=False) if display is not None else item.card.traditional or item.card.simplified)}",
            (
                f"{text.s('weak_card_score')}：`{item.score}`\n"
                f"{text.s('weak_card_reason')}："
                f"{', '.join(text.weak_reason_label(reason) for reason in item.reasons[:3]) or text.s('weak_card_evidence_missing')}"
            ),
            inline=False,
        )
        for index, item in enumerate(weak_cards[:10], start=1)
    )
    return _payload(text.s("weak_cards_title"), "", fields=fields, display=display)


def quiz_prompt_payload(
    prompt: QuizPrompt,
    prefix: str | None = None,
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return a fill-in-the-blank quiz prompt payload."""
    text = _text(text)
    return _payload(
        prefix or text.s("quiz_prefix_default"),
        prompt.prompt_text,
        fields=(
            DiscordEmbedFieldSpec(
                text.s("quiz_word_bank_field"),
                format_quiz_word_bank(prompt, text=text, display=display),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("quiz_answer_field"),
                text.s(
                    "quiz_answer_instruction"
                    if prompt.choices
                    else "quiz_text_answer_instruction"
                ),
                inline=False,
            ),
        ),
        color=PRACTICE_BLUE,
        display=display,
    )


def format_quiz_word_bank(prompt: QuizPrompt, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> str:
    """Return the quiz word bank."""
    text = _text(text)
    if not prompt.choices:
        return text.s("quiz_word_bank_empty")
    return "\n".join(f"{index}. {choice}" for index, choice in enumerate(prompt.choices, start=1))


def quiz_result_payload(result: QuizResult, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return a quiz result payload."""
    text = _text(text)
    if result.correct:
        return _payload(
            text.s("quiz_correct_title"),
            text.s("quiz_correct_message"),
            fields=(
                DiscordEmbedFieldSpec(
                    text.s("quiz_original_sentence_field"),
                    result.original_sentence,
                    inline=False,
                ),
            ),
            color=PRACTICE_GREEN,
            display=display,
        )
    return _payload(
        text.s("quiz_incorrect_title"),
        text.s("quiz_incorrect_message"),
        fields=(
            DiscordEmbedFieldSpec(
                text.s("quiz_expected_answer_field"),
                " / ".join(result.expected_answers),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("quiz_original_sentence_field"),
                result.original_sentence,
                inline=False,
            ),
        ),
        color=PRACTICE_YELLOW,
        display=display,
    )


def dictation_prompt_payload(card: PracticeCard, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return an audio dictation prompt payload."""
    text = _text(text)
    label = display.word(card.traditional, card.simplified, paired=False) if display is not None else card.traditional or card.simplified
    return _payload(
        text.s("audio_dictation_title"),
        text.s("audio_dictation_prompt"),
        fields=(
            DiscordEmbedFieldSpec(
                text.s("reading_prompt_word_field"), label, inline=False
            ),
        ),
        display=display,
    )


def dictation_result_payload(
    card: PracticeCard,
    *,
    correct: bool,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return an audio dictation result payload."""
    text = _text(text)
    fields = [DiscordEmbedFieldSpec(text.s("quiz_original_sentence_field"), card.example_text, inline=False)]
    if not correct and card.definition_text:
        fields.append(DiscordEmbedFieldSpec(text.s("card_definition_label"), (display.text(card.definition_text) if display is not None else card.definition_text)[:700], inline=False))
    return _payload(
        text.s(
            "audio_dictation_result_success"
            if correct
            else "audio_dictation_result_review"
        ),
        text.s("audio_dictation_result_message"),
        fields=tuple(fields),
        color=PRACTICE_GREEN if correct else PRACTICE_YELLOW,
        display=display,
    )


def reading_drill_payload(drill: ReadingDrill, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return the reading drill prompt as an embed payload."""
    text = _text(text)
    question_lines = "\n".join(
        f"{index}. {question.question}" for index, question in enumerate(drill.questions, start=1)
    )
    words = ", ".join((display.word(card.traditional, card.simplified, paired=False) if display is not None and display.mode != "both" else card.simplified or card.traditional) for card in drill.cards)
    return _payload(
        text.s("reading_title"),
        drill.passage,
        fields=(
            DiscordEmbedFieldSpec(
                text.s("reading_prompt_word_field"),
                words or text.s("reading_no_words"),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("reading_prompt_question_field"),
                question_lines or text.s("reading_no_questions"),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("quiz_answer_field"),
                text.s("reading_answer_instruction"),
                inline=False,
            ),
        ),
        display=display,
    )


def split_numbered_answers(text: str, expected_count: int) -> list[str]:
    """Return answers mapped deterministically to reading questions."""
    if expected_count <= 0:
        return []
    numbered = _numbered_answer_map(text)
    if len(numbered) >= 2:
        return _answers_from_numbered_map(numbered, expected_count)
    return _answers_from_lines(text, expected_count)


def _numbered_answer_map(text: str, *, display: ChineseDisplayFormatter | None = None) -> dict[int, str]:
    matches = list(re.finditer(r"(?m)^\s*(\d+)[.)、．]\s*", text))
    if not matches:
        return {}
    answers: dict[int, str] = {}
    for index, match in enumerate(matches):
        question_num = int(match.group(1))
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        answer = text[start:end].strip()
        if answer:
            answers[question_num] = answer
    return answers


def _answers_from_numbered_map(numbered: dict[int, str], expected_count: int, *, display: ChineseDisplayFormatter | None = None) -> list[str]:
    return [numbered.get(index, "") for index in range(1, expected_count + 1)]


def _answers_from_lines(text: str, expected_count: int, *, display: ChineseDisplayFormatter | None = None) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) == expected_count:
        return lines
    if len(lines) > 1:
        return _pad_answers(lines[:expected_count], expected_count)
    return _pad_answers([text.strip()], expected_count)


def _pad_answers(answers: list[str], expected_count: int) -> list[str]:
    padded = answers[:expected_count]
    padded.extend("" for _ in range(expected_count - len(padded)))
    return padded


def _first_definition_line(definition: str, max_length: int = 95, *, display: ChineseDisplayFormatter | None = None) -> str:
    if display is not None:
        definition = display.text(definition)
    cleaned = definition.replace("\n", " ").strip()
    cleaned = re.sub(r"(?<=\S)(\d+\.)", r" \1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"^\d+\.\s*", "", cleaned)
    if not cleaned:
        return ""
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max_length - 3].rstrip() + "..."


def reading_grade_payload(grade: ReadingGrade, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return a reading-style grade payload."""
    text = _text(text)
    fields = tuple(
        DiscordEmbedFieldSpec(
            f"{item.question_num}. {text.s('reading_result_correct' if item.correct else 'reading_result_wrong')}",
            item.feedback or text.s("reading_result_feedback_empty"),
            inline=False,
        )
        for item in grade.results
    )
    return _payload(
        text.s("reading_result_title"),
        text.s("reading_result_score", score=grade.score)
        + (f"\n{grade.overall_feedback}" if grade.overall_feedback else ""),
        fields=fields,
        color=PRACTICE_GREEN if grade.score >= 0.7 else PRACTICE_YELLOW,
        display=display,
    )


def audio_passage_questions_payload(
    drill: ReadingDrill,
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return the audio passage prompt as an embed payload."""
    text = _text(text)
    question_lines = "\n".join(
        f"{index}. {question.question}" for index, question in enumerate(drill.questions, start=1)
    )
    words = ", ".join((display.word(card.traditional, card.simplified, paired=False) if display is not None and display.mode != "both" else card.simplified or card.traditional) for card in drill.cards)
    return _payload(
        text.s("audio_passage_title"),
        text.s("audio_passage_prompt"),
        fields=(
            DiscordEmbedFieldSpec(
                text.s("reading_prompt_word_field"),
                words or text.s("reading_no_words"),
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                text.s("reading_prompt_question_field"),
                question_lines or text.s("reading_no_questions"),
                inline=False,
            ),
        ),
        display=display,
    )


def audio_passage_grade_payload(
    drill: ReadingDrill,
    grade: ReadingGrade,
    *,
    text: PracticeTextPack | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return the audio passage grade plus revealed passage."""
    text = _text(text)
    payload = reading_grade_payload(grade, text=text, display=display)
    grade_embed = payload.embeds[0]
    return DiscordMessagePayload(
        embeds=(
            DiscordEmbedSpec(
                title=text.s("audio_passage_grade_title"),
                description=grade_embed.description,
                color=grade_embed.color,
                fields=grade_embed.fields
                + (DiscordEmbedFieldSpec(text.s("audio_passage_text_field"), drill.passage, inline=False),),
            ),
        )
    )


def writing_drill_payload(drill: WritingDrill, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return a writing drill prompt payload."""
    text = _text(text)
    return _payload(
        text.s("writing_title"),
        _writing_prompt_description(drill, text=text, display=display),
        fields=(
            DiscordEmbedFieldSpec(
                text.s("quiz_answer_field"),
                text.s("writing_answer_instruction"),
                inline=False,
            ),
        ),
        display=display,
    )


def writing_grade_payload(grade: WritingGrade, *, text: PracticeTextPack | None = None, display: ChineseDisplayFormatter | None = None) -> DiscordMessagePayload:
    """Return a writing grade payload."""
    text = _text(text)
    fields = []
    for item in grade.results:
        status = text.s("reading_result_correct" if item.correct else "reading_result_wrong")
        if not item.sentence_found:
            status = text.s("writing_missing_sentence")
        fields.append(
            DiscordEmbedFieldSpec(
                f"{item.word}: {status}",
                item.feedback or text.s("reading_result_feedback_empty"),
                inline=False,
            )
        )
    return _payload(
        text.s("writing_result_title"),
        text.s("reading_result_score", score=grade.score)
        + (f"\n{grade.overall_feedback}" if grade.overall_feedback else ""),
        fields=tuple(fields),
        color=PRACTICE_GREEN if grade.score >= 0.7 else PRACTICE_YELLOW,
        display=display,
    )


def _payload(
    title: str,
    description: str,
    *,
    fields: tuple[DiscordEmbedFieldSpec, ...] = (),
    color: int = PRACTICE_BLUE,
    footer: str = "",
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    return DiscordMessagePayload(
        embeds=(
            DiscordEmbedSpec(
                title=title,
                description=description,
                color=color,
                fields=fields,
                footer=footer,
            ),
        )
    )


def _card_list_value(card: PracticeCard, *, text: PracticeTextPack, display: ChineseDisplayFormatter | None = None) -> str:
    lines = [f"{text.s('card_pinyin_label')}：`{card.pinyin or text.s('card_missing_pinyin')}`"]
    definition = _first_definition_line(card.definition_text, max_length=240, display=display)
    if definition:
        lines.append(f"{text.s('card_definition_label')}：{definition}")
    if card.example_text:
        lines.append(f"{text.s('card_example_label')}：{(display.text(card.example_text) if display is not None else card.example_text)[:240]}")
    return "\n".join(lines)


def _writing_prompt_description(drill: WritingDrill, *, text: PracticeTextPack, display: ChineseDisplayFormatter | None = None) -> str:
    if text.locale == "zh":
        return drill.prompt_text
    lines = [text.s("writing_prompt_intro"), ""]
    for index, card in enumerate(drill.cards, start=1):
        label = (display.word(card.traditional, card.simplified, paired=False) if display is not None and display.mode != "both" else card.simplified or card.traditional)
        definition = card.definition_text.replace("\n", " ").strip()
        lines.append(f"{index}. {label} ({card.pinyin}) - {definition}")
    return "\n".join(lines).strip()


def _text(text: PracticeTextPack | None) -> PracticeTextPack:
    return text or CHINESE_PRACTICE_TEXT
