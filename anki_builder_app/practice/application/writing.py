"""Writing drill generation and grading for existing Anki cards."""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from anki_builder_app.practice.application.ports import PracticeLLMProvider
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    WritingDrill,
    WritingGrade,
    WritingGradeItem,
)

from .prompts import practice_system_prompt

WRITING_DRILL_SYSTEM_PROMPT = (
    "You are a Mandarin Chinese teacher. Use Simplified Chinese. "
    "Respond in JSON only. No markdown, no preamble."
)


class WritingDrillProvider(Protocol):
    """Interface for writing drill prompt creation and grading."""

    def generate(self, cards: tuple[PracticeCard, ...]) -> WritingDrill:
        """Return a writing drill using the provided Anki cards."""

    def grade(self, drill: WritingDrill, answer: str) -> WritingGrade:
        """Return LLM feedback for a writing drill submission."""


class LLMSentenceWritingProvider:
    """Create sentence-writing drills and grade them with a practice LLM."""

    def __init__(
        self,
        llm_provider: PracticeLLMProvider,
        *,
        target_register: str,
        register_grading_enabled: bool,
        persona_prompt: str = "",
    ) -> None:
        self.llm_provider = llm_provider
        self.target_register = _clean_target_register(target_register)
        self.register_grading_enabled = register_grading_enabled
        self.persona_prompt = persona_prompt

    def generate(self, cards: tuple[PracticeCard, ...]) -> WritingDrill:
        """Return a sentence-writing drill for the selected cards."""
        return WritingDrill(
            cards=cards,
            prompt_text=build_sentence_prompt(cards, target_register=self.target_register),
        )

    def grade(self, drill: WritingDrill, answer: str) -> WritingGrade:
        """Return LLM grading for submitted writing sentences."""
        response = self.llm_provider.generate(
            practice_system_prompt(WRITING_DRILL_SYSTEM_PROMPT, self.persona_prompt),
            _build_grading_prompt(
                drill,
                answer,
                target_register=self.target_register,
                register_grading_enabled=self.register_grading_enabled,
            ),
        )
        payload = _loads_json_object(response)
        return WritingGrade(
            results=_parse_grade_items(payload.get("results")),
            score=_parse_score(payload.get("score")),
            overall_feedback=str(payload.get("overall_feedback", "")).strip(),
        )


def build_sentence_prompt(
    cards: tuple[PracticeCard, ...],
    *,
    target_register: str | None = None,
) -> str:
    """Return the Discord prompt for a sentence-writing drill."""
    lines = ["请为每个词各写一个自然的普通话句子，每行一个句子。"]
    instruction = writing_register_instruction(target_register=target_register)
    if instruction:
        lines.append(instruction)
    for index, card in enumerate(cards, start=1):
        label = card.simplified or card.traditional
        definition = card.definition_text.replace("\n", " ").strip()
        lines.append(f"{index}. {label} ({card.pinyin}) - {definition}")
    return "\n".join(lines)


def _build_grading_prompt(
    drill: WritingDrill,
    answer: str,
    *,
    target_register: str | None = None,
    register_grading_enabled: bool | None = None,
) -> str:
    return (
        "学生需要为每个词各写一个普通话句子。\n"
        "请逐词检查：是否提交了句子、是否使用了目标词、语法是否正确、用词是否自然。\n"
        f"{writing_register_grading_instruction(target_register=target_register, enabled=register_grading_enabled)}\n"
        "所有 feedback 和 overall_feedback 必须使用简体中文，不要使用英文反馈。\n\n"
        f"词语：\n{_format_cards(drill.cards)}\n\n"
        f"学生回答：\n{answer}\n\n"
        "只返回下面格式的 JSON：\n"
        '{"results":[{"word":"...","sentence_found":true,"correct":true,"feedback":"..."}],'
        '"score":0.0,"overall_feedback":"..."}'
    )


def writing_register_instruction(target_register: str | None = None) -> str:
    """Return user-facing register instruction for writing prompts."""
    target = _clean_target_register(target_register or "formal")
    if target == "formal":
        return "请使用正式、偏书面的普通话，避免网络用语、聊天语气词和过于随意的表达。"
    if target == "spoken":
        return "请使用自然的口语普通话，但句子仍要语法清楚。"
    return "请使用清楚、中性的普通话；除非词语本身需要，否则避免俚语。"


def writing_register_grading_instruction(
    target_register: str | None = None,
    enabled: bool | None = None,
) -> str:
    """Return grading instruction for the configured writing register."""
    if not (True if enabled is None else enabled):
        return ""
    target = _clean_target_register(target_register or "formal")
    if target == "formal":
        return (
            "还要评估语体：句子应该正式、偏书面。"
            "如果出现俚语、网络用语、聊天语气词或过于口语的表达，请扣分并在中文反馈中说明。"
        )
    if target == "spoken":
        return "还要评估语体：句子可以自然口语化，但不能含糊或不合语法。"
    return "还要评估语体：句子应使用清楚、中性的普通话。"


def writing_register_observation_tags(feedback: str) -> tuple[str, ...]:
    """Return structured register tags inferred from grading feedback."""
    text = feedback.casefold()
    tags: list[str] = []
    if any(token in text for token in ("too casual", "overly casual", "slang", "internet language", "口语", "口語", "随意", "隨意", "不够正式", "不夠正式")):
        tags.append("register_too_casual")
    if any(token in text for token in ("formal", "written register", "正式", "书面", "書面")) and not tags:
        tags.append("good_formal_register")
    return tuple(tags)


def _clean_target_register(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned in {"formal", "neutral", "spoken"}:
        return cleaned
    return "formal"


def _format_cards(cards: tuple[PracticeCard, ...]) -> str:
    lines = []
    for card in cards:
        label = card.simplified or card.traditional
        lines.append(f"- {label} ({card.pinyin}): {card.definition_text}")
    return "\n".join(lines)


def _loads_json_object(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text.strip(), flags=re.S)
    if not match:
        raise ValueError("LLM response did not contain a JSON object")
    payload = json.loads(match.group(0))
    if not isinstance(payload, dict):
        raise ValueError("LLM response JSON was not an object")
    return payload


def _parse_grade_items(value: Any) -> tuple[WritingGradeItem, ...]:
    if not isinstance(value, list):
        raise ValueError("writing grade response did not include results")
    items: list[WritingGradeItem] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        word = str(item.get("word", "")).strip()
        if not word:
            continue
        items.append(
            WritingGradeItem(
                word=word,
                sentence_found=bool(item.get("sentence_found")),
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
