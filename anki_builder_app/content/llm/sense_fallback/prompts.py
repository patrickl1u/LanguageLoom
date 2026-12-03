"""Pure prompt construction for sense-fallback model operations."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from .models import (
    ExampleGenerationResult,
    LlmDefinitionTask,
    LlmExampleTask,
    LlmFallbackSense,
    SenseFallbackConfig,
)


def definition_system_prompt() -> str:
    """Return the system prompt for missing definition fallback."""

    return (
        "You generate concise English definitions for Mandarin Anki "
        "vocabulary-card senses. You are strict about part of speech and "
        "sibling-sense separation. Return JSON only. Do not include examples, "
        "pinyin, source names, or citations."
    )


def definition_user_prompt(
    task: LlmDefinitionTask,
    config: SenseFallbackConfig | None = None,
) -> str:
    """Return the user prompt for missing definition fallback."""

    return f"""
Generate one concise English definition for this unresolved vocabulary-card sense.

Target:
{json.dumps(definition_task_prompt_payload(task, config), ensure_ascii=False, indent=2)}

Requirements:
- Define only the requested part of speech.
- Avoid sibling senses listed in the payload.
- Do not write a Mandarin example sentence.
- Do not invent source names or corpus citations.
- If the sense is unclear or not safely separable from siblings, return an empty definition and explain briefly in notes.

Return JSON:
{{
  "definition": "concise English gloss",
  "confidence": 0.0,
  "notes": "short note"
}}
""".strip()


def generator_system_prompt() -> str:
    """Return the system prompt for generated Mandarin examples."""

    return (
        "You generate Mandarin example sentences for Anki vocabulary cards. "
        "You are strict about sense accuracy and natural modern Mandarin. "
        "Your output is only for audit review, not automatic deck insertion. "
        "Do not invent corpus citations. Do not include English in examples. "
        "Return JSON only."
    )


def generator_user_prompt(
    task: LlmExampleTask,
    *,
    candidate_count: int,
    config: SenseFallbackConfig | None = None,
) -> str:
    """Return the user prompt for generated Mandarin example candidates."""

    return f"""
Generate {candidate_count} Mandarin sentence candidates for one unresolved or suspended vocabulary-card sense.

Target:
{json.dumps(task_prompt_payload(task, config), ensure_ascii=False, indent=2)}

Requirements:
- Use the exact target word form or its simplified/traditional variant in every sentence.
- The sentence must demonstrate the target sense, not just contain the word.
- Avoid every sibling sense listed in the payload.
- Avoid the rejected/current corpus example's meaning.
- If POS is Verb, the target word must function as a verb or predicate; do not rely only on derived nouns such as 內卷化/内卷化, 內卷狀態/内卷状态, or 內卷現象/内卷现象.
- If the word is slang or current internet language, prefer examples that sound like real casual Mandarin, not sanitized textbook sentences.
- Prefer natural Mandarin a native speaker might actually write or say.
- Keep most sentences concise, roughly 8-30 Chinese characters unless context is necessary.
- Do not write a dictionary definition.
- Do not include English, pinyin, glosses, source names, or explanations inside the sentence.
- If the sense is only natural in a fixed idiom, you may use that idiom and explain that in rationale.

Return JSON:
{{
  "candidates": [
    {{
      "zh": "中文句子。",
      "rationale": "short English rationale identifying the sense",
      "register": "modern|formal|technical|slang|idiom|literary"
    }}
  ],
  "notes": "short note about any difficulty or idiom-only issue"
}}
""".strip()


def judge_system_prompt() -> str:
    """Return the system prompt for strict generated-example judging."""

    return (
        "You are a strict Mandarin example judge for language-learning cards. "
        "Reject examples that are unnatural, ambiguous, dictionary-like, "
        "English-shaped, formulaic, over-explanatory, or demonstrate a sibling "
        "sense instead of the target sense. Generated examples are never corpus "
        "evidence. Your job is to surface review candidates or useful search "
        "cues, not to approve deck-ready examples. Return JSON only."
    )


def judge_user_prompt(
    task: LlmExampleTask,
    generation: ExampleGenerationResult,
    *,
    config: SenseFallbackConfig | None = None,
) -> str:
    """Return the user prompt for strict generated-example judging."""

    candidates = [asdict(candidate) for candidate in generation.candidates]
    return f"""
Judge generated Mandarin examples for one unresolved or suspended vocabulary-card sense.

Target payload:
{json.dumps(task_prompt_payload(task, config), ensure_ascii=False, indent=2)}

Generated candidates:
{json.dumps(candidates, ensure_ascii=False, indent=2)}

Decision rules:
- Generated examples are never corpus evidence and must not be treated as deck-ready examples by this judge.
- Mark review_candidate only if the sentence naturally demonstrates the target sense and not a sibling sense.
- Reject if it sounds like a definition, translationese, or an artificial sentence.
- Reject if the collocation sounds awkward, too sanitized, or unlike something a native speaker would say/write.
- Reject if the target word is only present but the sense is not obvious.
- For Verb targets, reject examples where the target appears only in a nominalized or derived phrase, such as X化, X狀態/X状态, or X現象/X现象.
- If the target really belongs to a fixed idiom rather than a standalone word card, row_decision should be prefer_idiom_card.
- For slang, very current usage, dialect, or register-sensitive examples, use needs_native_review unless you are highly confident.
- If your reason says native speaker confirmation is needed, row_decision must be needs_native_review.
- If the target payload notes suggest this is an idiom-card issue, use prefer_idiom_card unless a standalone non-idiom example is unquestionably natural.
- If at least one generated sentence is useful only as a human-review candidate, row_decision should be llm_review_candidate.
- If no generated candidate is worth reviewing, row_decision should be no_good_llm_candidate.
- If the row is unclear, row_decision should be manual_review.

Return JSON:
{{
  "row_decision": "llm_review_candidate|prefer_idiom_card|needs_native_review|merge_or_drop|manual_review|no_good_llm_candidate",
  "row_reason": "short reason",
  "suggested_search_cues": ["short Chinese phrase useful for corpus/web retrieval"],
  "candidates": [
    {{
      "zh": "same Chinese sentence",
      "decision": "review_candidate|reject",
      "sense_match_score": 0.0,
      "pos_match_score": 0.0,
      "naturalness_score": 0.0,
      "study_value_score": 0.0,
      "ambiguity_score": 0.0,
      "reason": "short reason"
    }}
  ]
}}
""".strip()


def definition_task_prompt_payload(
    task: LlmDefinitionTask,
    config: SenseFallbackConfig | None = None,
) -> dict[str, Any]:
    """Return auditable JSON payload for a definition fallback prompt."""

    return {
        **_identity_payload(config),
        "target": {
            "term": task.term,
            "primary": task.primary,
            "secondary": task.secondary,
            "script_variants": _script_variants(
                task.term,
                task.primary,
                task.secondary,
            ),
            "part_of_speech": task.part_of_speech,
            "pronunciation": task.pronunciation,
            "current_definition": task.current_definition,
            "current_definition_source": task.current_definition_source,
        },
        "sibling_senses": _senses_payload(task.sibling_senses),
        "notes": task.notes,
    }


def task_prompt_payload(
    task: LlmExampleTask,
    config: SenseFallbackConfig | None = None,
) -> dict[str, Any]:
    """Return auditable JSON payload for generation and judging prompts."""

    return {
        **_identity_payload(config),
        "target": {
            "term": task.term,
            "primary": task.primary,
            "secondary": task.secondary,
            "script_variants": _script_variants(
                task.term,
                task.primary,
                task.secondary,
            ),
            "part_of_speech": task.part_of_speech,
            "pronunciation": task.pronunciation,
            "sense_index": task.sense_index,
            "definition": task.definition,
        },
        "sibling_senses": _senses_payload(task.sibling_senses),
        "current_example": {
            "zh": task.current_example,
            "source": task.current_example_source,
        },
        "rejected_example": {
            "zh": task.rejected_example,
            "source": task.rejected_example_source,
        },
        "notes": task.notes,
    }


def _identity_payload(
    config: SenseFallbackConfig | None,
) -> dict[str, str]:
    if config is None:
        return {}
    return {
        "profile_id": config.profile_id,
        "language_pack_id": config.language_pack_id,
        "card_template_id": config.card_template_id,
        "provider_id": config.provider_id,
        "prompt_version": config.prompt_version,
    }


def _script_variants(*values: str) -> list[str]:
    variants: list[str] = []
    for value in values:
        cleaned = str(value or "").strip()
        if cleaned and cleaned not in variants:
            variants.append(cleaned)
    return variants


def _senses_payload(
    senses: Sequence[LlmFallbackSense],
) -> list[dict[str, Any]]:
    return [
        {
            "sense_index": sense.sense_index,
            "definition": sense.definition,
        }
        for sense in senses
    ]
