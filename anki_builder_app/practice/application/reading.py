"""Reading drill generation and grading for existing Anki card examples."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from anki_builder_app.languages.chinese.script import to_simplified

from anki_builder_app.practice.application.ports import (
    PracticeLLMProvider,
    PracticePassageCache,
    ReadingContextProvider,
)
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    ReadingDrill,
    ReadingGrade,
    ReadingGradeItem,
    ReadingQuestion,
)

from .prompts import practice_system_prompt

READING_DRILL_SYSTEM_PROMPT = (
    "You are a Mandarin Chinese teacher. Use Simplified Chinese. "
    "Respond in JSON only. No markdown, no preamble."
)
READING_QUESTION_COUNT = 3


class ReadingDrillProvider(Protocol):
    """Interface for reading drill question generation and grading."""

    def generate(self, cards: tuple[PracticeCard, ...], user_id: int | None = None) -> ReadingDrill:
        """Return a reading drill using the provided Anki cards."""

    def grade(self, drill: ReadingDrill, answers: tuple[str, ...]) -> ReadingGrade:
        """Return LLM feedback for submitted reading answers."""


class LLMReadingDrillProvider:
    """Create and grade reading drills with a practice LLM provider."""

    def __init__(
        self,
        llm_provider: PracticeLLMProvider,
        context_provider: ReadingContextProvider,
        passage_cache: PracticePassageCache,
        *,
        persona_prompt: str = "",
        consume_prepared_passages: bool = True,
    ) -> None:
        self.llm_provider = llm_provider
        self.context_provider = context_provider
        self.passage_cache = passage_cache
        self.persona_prompt = persona_prompt
        self.consume_prepared_passages = consume_prepared_passages

    def generate(self, cards: tuple[PracticeCard, ...], user_id: int | None = None) -> ReadingDrill:
        """Return a reading drill built from existing card examples."""
        passage_id, passage, cached_questions = _cached_or_example_passage(
            cards,
            user_id,
            self.context_provider,
            self.passage_cache,
            consume_prepared_passages=self.consume_prepared_passages,
        )
        if cached_questions:
            return ReadingDrill(
                cards=cards,
                passage=passage,
                questions=cached_questions,
                passage_id=passage_id,
            )
        response = self.llm_provider.generate(
            practice_system_prompt(READING_DRILL_SYSTEM_PROMPT, self.persona_prompt),
            _build_generation_prompt(cards, passage),
        )
        payload = _loads_json_object(response)
        questions = _parse_questions(payload.get("questions"), max_questions=_question_count(cards))
        return ReadingDrill(cards=cards, passage=passage, questions=questions, passage_id=passage_id)

    def grade(self, drill: ReadingDrill, answers: tuple[str, ...]) -> ReadingGrade:
        """Return LLM grading for a completed reading drill."""
        normalized_answers = _normalize_answer_count(drill, answers)
        if _all_answers_are_unknown(normalized_answers):
            return _unknown_answers_grade(drill)
        response = self.llm_provider.generate(
            practice_system_prompt(READING_DRILL_SYSTEM_PROMPT, self.persona_prompt),
            _build_grading_prompt(drill, normalized_answers),
        )
        payload = _loads_json_object(response)
        return ReadingGrade(
            results=_parse_grade_items(payload.get("results")),
            score=_parse_score(payload.get("score")),
            overall_feedback=str(payload.get("overall_feedback", "")).strip(),
        )


def build_example_passage(
    cards: tuple[PracticeCard, ...],
    context_provider: ReadingContextProvider | None = None,
) -> str:
    """Return a Simplified Chinese passage assembled from card example sentences."""
    examples: list[str] = []
    seen: set[str] = set()
    for card in cards:
        context = context_provider.context_for_card(card) if context_provider else None
        example = to_simplified((context or card.example_text).strip())
        if not example or example in seen:
            continue
        seen.add(example)
        examples.append(example)
    return "\n".join(examples)


def _cached_or_example_passage(
    cards: tuple[PracticeCard, ...],
    user_id: int | None,
    context_provider: ReadingContextProvider,
    passage_cache: PracticePassageCache,
    *,
    consume_prepared_passages: bool = True,
) -> tuple[int | None, str, tuple[ReadingQuestion, ...]]:
    if user_id is not None:
        passage = passage_cache.next_ready_for_cards(user_id, cards)
        if passage is not None:
            if consume_prepared_passages:
                passage_cache.mark_used(passage.id)
            return passage.id, passage.passage, _questions_from_json(passage.questions_json)
    return None, build_example_passage(cards, context_provider=context_provider), ()


def _build_generation_prompt(cards: tuple[PracticeCard, ...], passage: str) -> str:
    question_count = _question_count(cards)
    return (
        f"请为这段阅读练习生成正好 {question_count} 个理解问题。\n"
        "原文来自用户的 Anki 卡片，必须保持原样，不要改写。\n"
        "所有 question 和 answer 必须使用简体中文，不要使用英文。\n\n"
        "尽量覆盖不同词语。除非可用句子太少，否则不要围绕同一句反复提问。\n\n"
        f"词语：\n{_format_cards(cards)}\n\n"
        f"原文：\n{passage}\n\n"
        "只返回下面格式的 JSON：\n"
        '{"questions":[{"question":"...","answer":"..."}]}'
    )


def _build_grading_prompt(drill: ReadingDrill, answers: tuple[str, ...]) -> str:
    return (
        "请批改学生的阅读理解答案。意思正确时，可以接受措辞上的小差异。\n"
        "所有 feedback 和 overall_feedback 必须使用简体中文，不要使用英文反馈。\n\n"
        f"原文：\n{drill.passage}\n\n"
        f"问题和参考答案：\n{_format_questions(drill.questions)}\n\n"
        f"学生答案：\n{_format_answers(answers)}\n\n"
        "只返回有效 JSON。所有 key 和字符串都使用双引号；布尔值使用 true/false；字段和数组项之间必须有逗号。\n"
        "只返回下面格式的 JSON：\n"
        '{"results":[{"question_num":1,"correct":true,"feedback":"..."}],'
        '"score":0.0,"overall_feedback":"..."}'
    )


def _format_cards(cards: tuple[PracticeCard, ...]) -> str:
    lines = []
    for card in cards:
        label = to_simplified(card.simplified or card.traditional)
        lines.append(f"- {label} ({card.pinyin}): {card.definition_text}")
    return "\n".join(lines)


def _format_questions(questions: tuple[ReadingQuestion, ...]) -> str:
    return "\n".join(
        f"{index}. {question.question}\n参考答案：{question.answer}"
        for index, question in enumerate(questions, start=1)
    )


def _format_answers(answers: tuple[str, ...]) -> str:
    return "\n".join(
        f"{index}. {answer if answer else '（未作答）'}"
        for index, answer in enumerate(answers, start=1)
    )


def generate_questions_json(
    llm_provider: PracticeLLMProvider,
    cards: tuple[PracticeCard, ...],
    passage: str,
    *,
    persona_prompt: str = "",
) -> str:
    """Return serialized reading questions for a prepared passage."""
    response = llm_provider.generate(
        practice_system_prompt(READING_DRILL_SYSTEM_PROMPT, persona_prompt),
        _build_generation_prompt(cards, passage),
    )
    payload = _loads_json_object(response)
    questions = _parse_questions(payload.get("questions"), max_questions=_question_count(cards))
    return json.dumps(
        [{"question": question.question, "answer": question.answer} for question in questions],
        ensure_ascii=False,
    )


def _questions_from_json(value: str) -> tuple[ReadingQuestion, ...]:
    if not value.strip():
        return ()
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        return ()
    return _parse_questions(payload, max_questions=READING_QUESTION_COUNT)


def _normalize_answer_count(drill: ReadingDrill, answers: tuple[str, ...]) -> tuple[str, ...]:
    expected_count = len(drill.questions)
    normalized = [answer.strip() for answer in answers[:expected_count]]
    normalized.extend("" for _ in range(expected_count - len(normalized)))
    return tuple(normalized)


def _all_answers_are_unknown(answers: tuple[str, ...]) -> bool:
    return all(_is_unknown_answer(answer) for answer in answers)


def _is_unknown_answer(answer: str) -> bool:
    cleaned = answer.strip().casefold()
    compact = re.sub(r"[\s.。!！?？,，]", "", cleaned)
    return compact in {
        "",
        "idk",
        "dontknow",
        "donotknow",
        "不知道",
        "不懂",
        "不会",
        "不會",
        "没看懂",
        "沒看懂",
        "不知道答案",
    }


def _unknown_answers_grade(drill: ReadingDrill) -> ReadingGrade:
    return ReadingGrade(
        results=tuple(
            ReadingGradeItem(
                question_num=index,
                correct=False,
                feedback="没有作答；请回到原文找出相关信息后再回答。",
            )
            for index, _question in enumerate(drill.questions, start=1)
        ),
        score=0.0,
        overall_feedback="这次没有有效作答，分数为 0%。下次可以先回答你确定的一两题。",
    )


def _loads_json_object(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text.strip(), flags=re.S)
    if not match:
        raise ValueError("LLM response did not contain a JSON object")
    payload = _loads_json_with_repairs(match.group(0))
    if not isinstance(payload, dict):
        raise ValueError("LLM response JSON was not an object")
    return payload


def _loads_json_with_repairs(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as first_error:
        repaired = _repair_common_json_errors(text)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError as second_error:
            raise ValueError(
                "LLM returned malformed JSON. Try the drill again, or use a stronger Ollama model. "
                f"Parser error: {second_error.msg} at char {second_error.pos}"
            ) from first_error


def _repair_common_json_errors(text: str) -> str:
    repaired = text.strip()
    repaired = re.sub(r"\bTrue\b", "true", repaired)
    repaired = re.sub(r"\bFalse\b", "false", repaired)
    repaired = re.sub(r"\bNone\b", "null", repaired)
    repaired = re.sub(r'"\s*\n\s*"', '",\n"', repaired)
    repaired = re.sub(r'([}\]"])\s*\n\s*(")', r"\1,\n\2", repaired)
    repaired = re.sub(r'([}\]"])\s+("(?:score|overall_feedback|results|questions)"\s*:)', r"\1, \2", repaired)
    repaired = re.sub(r"(true|false|null|\d(?:\.\d+)?)\s+\"", r'\1, "', repaired)
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    return repaired


def _parse_questions(value: Any, max_questions: int = 3) -> tuple[ReadingQuestion, ...]:
    if not isinstance(value, list):
        raise ValueError("reading drill response did not include questions")
    questions: list[ReadingQuestion] = []
    for item in value[:max_questions]:
        if not isinstance(item, dict):
            continue
        question = to_simplified(str(item.get("question", "")).strip())
        answer = to_simplified(str(item.get("answer", "")).strip())
        if question and answer:
            questions.append(ReadingQuestion(question=question, answer=answer))
    if not questions:
        raise ValueError("reading drill response did not include usable questions")
    return tuple(questions)


def _parse_grade_items(value: Any) -> tuple[ReadingGradeItem, ...]:
    if not isinstance(value, list):
        raise ValueError("reading grade response did not include results")
    items: list[ReadingGradeItem] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            continue
        items.append(
            ReadingGradeItem(
                question_num=int(item.get("question_num") or index),
                correct=bool(item.get("correct")),
                feedback=str(item.get("feedback", "")).strip(),
            )
        )
    return tuple(items)


def _parse_score(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(score, 1.0))


def _question_count(cards: tuple[PracticeCard, ...]) -> int:
    return READING_QUESTION_COUNT
