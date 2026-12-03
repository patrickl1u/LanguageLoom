"""LLM-assisted sense matching for candidate Chinese example sentences."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Sequence

from anki_builder_app.content.llm.ollama import OllamaChatClient, invalid_ollama_response


DEFAULT_MODEL = "qwen3:14b"
DEFAULT_ACCEPT_THRESHOLD = 0.85
DEFAULT_TIMEOUT_SECONDS = 120
DEFAULT_RATER_TEMPERATURE = 0.0
DEFAULT_RATER_TOP_P = 0.2
DEFAULT_RATER_TOP_K = 1
DEFAULT_RATER_SEED = 7
DEFAULT_RATER_NUM_PREDICT = 512


@dataclass(frozen=True)
class SenseMatchResult:
    """Structured judgment for whether a sentence matches a card sense."""

    decision: str
    confidence: float
    sense_score: float
    pos_score: float
    usefulness_score: float
    matched_definition_numbers: tuple[int, ...]
    reason: str

    @property
    def accepted(self) -> bool:
        """Return whether the candidate is safe to auto-accept."""
        return self.decision == "accept"


@dataclass(frozen=True)
class ContextualSense:
    """One candidate dictionary sense in a split-card bundle."""

    index: int
    definition: str


@dataclass(frozen=True)
class ContextualSenseRating:
    """Structured judgment for a target word's sense in one Chinese sentence."""

    decision: str
    confidence: float
    sense_score: float
    pos_score: float
    usefulness_score: float
    contextual_meaning_en: str
    matched_sense_indices: tuple[int, ...]
    best_sense_index: int | None
    reason: str

    @property
    def accepted(self) -> bool:
        """Return whether the candidate is safe to use for at least one sense."""
        return self.decision == "accept" and bool(self.matched_sense_indices)


@dataclass(frozen=True)
class SenseMatcherSettings:
    """Ollama transport settings for single-card sense matching."""

    model: str
    timeout_seconds: int

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("Sense matcher model is required")
        if self.timeout_seconds < 1:
            raise ValueError("Sense matcher timeout_seconds must be positive")


@dataclass(frozen=True)
class ContextualSenseRaterSettings:
    """Ollama transport and sampling settings for contextual sense rating."""

    model: str
    timeout_seconds: int
    temperature: float = DEFAULT_RATER_TEMPERATURE
    top_p: float = DEFAULT_RATER_TOP_P
    top_k: int = DEFAULT_RATER_TOP_K
    seed: int = DEFAULT_RATER_SEED
    num_predict: int = DEFAULT_RATER_NUM_PREDICT
    thinking: bool = False

    def __post_init__(self) -> None:
        SenseMatcherSettings(self.model, self.timeout_seconds)
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("Contextual rater temperature must be between 0 and 2")
        if not 0.0 <= self.top_p <= 1.0:
            raise ValueError("Contextual rater top_p must be between 0 and 1")
        if self.top_k < 1 or self.num_predict < 1:
            raise ValueError("Contextual rater top_k and num_predict must be positive")


class OllamaSenseMatcher:
    """Judge whether a candidate sentence matches an Anki card definition."""

    def __init__(self, settings: SenseMatcherSettings, client: OllamaChatClient) -> None:
        self.settings = settings
        self.client = client

    def judge(
        self,
        *,
        term: str,
        simplified: str,
        pos: str,
        pinyin: str,
        definition: str,
        sentence: str,
        source: str,
        deadline_monotonic: float | None = None,
    ) -> SenseMatchResult:
        """Return a calibrated sense-match judgment for one candidate sentence."""
        content = self.client.chat(
            operation="sense_match",
            model=self.settings.model,
            options={
                "temperature": 0.0,
                "top_p": 0.2,
                "num_ctx": 4096,
            },
            messages=[
                {"role": "system", "content": _system_prompt()},
                {
                    "role": "user",
                    "content": _user_prompt(
                        term=term,
                        simplified=simplified,
                        pos=pos,
                        pinyin=pinyin,
                        definition=definition,
                        sentence=sentence,
                        source=source,
                    ),
                },
            ],
            timeout_seconds=self.settings.timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        try:
            return _parse_result(content)
        except (TypeError, ValueError) as exc:
            raise invalid_ollama_response(
                "sense_match",
                "returned an invalid sense-match payload",
            ) from exc


class OllamaContextualSenseRater:
    """Judge which split-card sense a Chinese example sentence demonstrates."""

    def __init__(
        self,
        settings: ContextualSenseRaterSettings,
        client: OllamaChatClient,
    ) -> None:
        self.settings = settings
        self.client = client

    def rate(
        self,
        *,
        term: str,
        simplified: str,
        pos: str,
        pinyin: str,
        sentence: str,
        source: str,
        senses: Sequence[ContextualSense],
        existing_translation: str = "",
        deadline_monotonic: float | None = None,
    ) -> ContextualSenseRating:
        """Return a contextual sense judgment for one candidate sentence."""
        content = self.client.chat(
            operation="contextual_sense_rating",
            model=self.settings.model,
            options={
                "temperature": self.settings.temperature,
                "top_p": self.settings.top_p,
                "top_k": self.settings.top_k,
                "seed": self.settings.seed,
                "num_ctx": 8192,
                "num_predict": self.settings.num_predict,
            },
            messages=[
                {"role": "system", "content": _contextual_system_prompt()},
                {
                    "role": "user",
                    "content": _thinking_prefix(self.settings.model, self.settings.thinking)
                    + _contextual_user_prompt(
                        term=term,
                        simplified=simplified,
                        pos=pos,
                        pinyin=pinyin,
                        sentence=sentence,
                        source=source,
                        senses=senses,
                        existing_translation=existing_translation,
                    ),
                },
            ],
            timeout_seconds=self.settings.timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        try:
            return _parse_contextual_result(content, senses)
        except (TypeError, ValueError) as exc:
            raise invalid_ollama_response(
                "contextual_sense_rating",
                "returned an invalid contextual-sense payload",
            ) from exc


def _system_prompt() -> str:
    """Return the system prompt for the sense judge."""
    return (
        "You are a strict Mandarin Chinese vocabulary-card quality judge. "
        "Your job is NOT to generate examples. Your job is to decide whether a candidate sentence "
        "uses the target word in the same lexical sense as the card definition. "
        "Be conservative: do not accept merely because the target characters appear. "
        "Reject substring accidents, proper-name-only uses, different parts of speech, domain-specific senses "
        "not covered by the definition, mistranslations, and sentences where the word is not meaningfully useful. "
        "Avoid positivity bias: if uncertain, choose maybe, not accept. "
        "Avoid source bias: corpus, wiki, and Tatoeba examples are not automatically correct. "
        "Respond with JSON only."
    )


def _user_prompt(
    *,
    term: str,
    simplified: str,
    pos: str,
    pinyin: str,
    definition: str,
    sentence: str,
    source: str,
) -> str:
    """Return a one-shot prompt with score instructions and the target candidate."""
    return f"""
Scoring rubric:
- sense_score: 0.0-1.0. Does the word in the sentence match the card definition?
- pos_score: 0.0-1.0. Does the word function as the card POS?
- usefulness_score: 0.0-1.0. Is the sentence useful for learning this vocabulary card?
- matched_definition_numbers: list of definition numbers matched by the sentence. Use [] if none.
- confidence: 0.0-1.0. Overall confidence that this candidate should replace an LLM example.
- decision:
  - "accept" only if sense_score >= 0.85, pos_score >= 0.75, usefulness_score >= 0.65, and confidence >= 0.85
  - for multi-definition cards, "accept" if the candidate clearly matches at least one listed definition number
  - "maybe" for plausible but uncertain cases
  - "reject" for wrong sense, substring accidents, wrong POS, or weak examples

One-shot example:
{{
  "card": {{
    "term": "務實",
    "simplified": "务实",
    "pos": "Adj",
    "pinyin": "wùshí",
    "definition": "pragmatic; practical; realistic"
  }},
  "candidate": {{
    "sentence": "其後倫敦巴士服務實行私營化，這批都城巴士乃全數轉至7家新營辦商。",
    "source": "zhwiki"
  }},
  "correct_output": {{
    "decision": "reject",
    "confidence": 0.98,
    "sense_score": 0.0,
    "pos_score": 0.0,
    "usefulness_score": 0.0,
    "matched_definition_numbers": [],
    "reason": "The characters 務實 only appear across the phrase 服務實行, so this is a substring accident, not the adjective 務實/务实."
  }}
}}

Now judge this candidate:
{{
  "card": {{
    "term": {json.dumps(term, ensure_ascii=False)},
    "simplified": {json.dumps(simplified, ensure_ascii=False)},
    "pos": {json.dumps(pos, ensure_ascii=False)},
    "pinyin": {json.dumps(pinyin, ensure_ascii=False)},
    "definition": {json.dumps(definition, ensure_ascii=False)}
  }},
  "candidate": {{
    "sentence": {json.dumps(sentence, ensure_ascii=False)},
    "source": {json.dumps(source, ensure_ascii=False)}
  }}
}}

Return exactly this JSON shape:
{{
  "decision": "accept|maybe|reject",
  "confidence": 0.0,
  "sense_score": 0.0,
  "pos_score": 0.0,
  "usefulness_score": 0.0,
  "matched_definition_numbers": [],
  "reason": "brief reason"
}}
""".strip()


def _contextual_system_prompt() -> str:
    """Return the system prompt for multi-sense contextual rating."""
    return (
        "You are a strict Mandarin vocabulary sense rater for Anki audit data. "
        "Your job is to identify what the target Chinese word means in the given Chinese sentence, "
        "then map that contextual meaning to one or more candidate dictionary senses. "
        "Do not generate card text. Do not translate the full sentence. "
        "Trust the Chinese sentence over any existing English translation. "
        "Use an existing English translation only as weak supporting context, never as proof. "
        "Be conservative: if the sentence merely contains the target word but does not clearly demonstrate "
        "a listed sense, choose maybe or reject. "
        "Reject substring accidents, proper-name-only uses, wrong POS, and loose translations that omit the target meaning. "
        "Do not include chain-of-thought, hidden reasoning, markdown, or <think> blocks. "
        "Respond with JSON only."
    )


def _thinking_prefix(model: str, thinking: bool) -> str:
    """Return a Qwen thinking-mode directive for deterministic rating."""

    if thinking:
        return ""
    if "qwen3" in model.casefold():
        return "/no_think\n"
    return ""


def _contextual_user_prompt(
    *,
    term: str,
    simplified: str,
    pos: str,
    pinyin: str,
    sentence: str,
    source: str,
    senses: Sequence[ContextualSense],
    existing_translation: str = "",
) -> str:
    """Return a prompt for contextual sense rating."""
    sense_payload = [
        {"index": sense.index, "definition": sense.definition}
        for sense in senses
    ]
    return f"""
Task order:
1. Read the Chinese sentence and infer the target word's contextual meaning.
2. Only after that, compare the contextual meaning to the candidate senses.
3. Decide whether this example is useful for learning the matched sense.

Decision guidance:
- "accept": the Chinese sentence clearly demonstrates one listed sense and the POS is compatible.
- "maybe": plausible but weak, generic, too context-dependent, or the sentence does not distinguish close senses.
- "reject": wrong sense, wrong POS, substring accident, proper-name-only use, or not useful for learning.
- Existing English translations may be loose. If they conflict with the Chinese, trust the Chinese.

Input:
{{
  "target": {{
    "term": {json.dumps(term, ensure_ascii=False)},
    "simplified": {json.dumps(simplified, ensure_ascii=False)},
    "pos": {json.dumps(pos, ensure_ascii=False)},
    "pinyin": {json.dumps(pinyin, ensure_ascii=False)}
  }},
  "candidate": {{
    "sentence_zh": {json.dumps(sentence, ensure_ascii=False)},
    "existing_translation_en": {json.dumps(existing_translation, ensure_ascii=False)},
    "source": {json.dumps(source, ensure_ascii=False)}
  }},
  "candidate_senses": {json.dumps(sense_payload, ensure_ascii=False, indent=2)}
}}

Return exactly this JSON shape:
{{
  "decision": "accept|maybe|reject",
  "confidence": 0.0,
  "sense_score": 0.0,
  "pos_score": 0.0,
  "usefulness_score": 0.0,
  "contextual_meaning_en": "short gloss of target word in this sentence",
  "matched_sense_indices": [],
  "best_sense_index": null,
  "reason": "brief reason"
}}
""".strip()


def _parse_result(response: str) -> SenseMatchResult:
    """Parse and normalize the LLM JSON response."""
    payload = json.loads(_extract_json_object(response))
    if not isinstance(payload, dict):
        raise ValueError("sense-match response must be a JSON object")
    decision = str(payload.get("decision", "reject")).strip().lower()
    if decision not in {"accept", "maybe", "reject"}:
        decision = "reject"
    return SenseMatchResult(
        decision=decision,
        confidence=_clamp_float(payload.get("confidence", 0.0)),
        sense_score=_clamp_float(payload.get("sense_score", 0.0)),
        pos_score=_clamp_float(payload.get("pos_score", 0.0)),
        usefulness_score=_clamp_float(payload.get("usefulness_score", 0.0)),
        matched_definition_numbers=_definition_numbers(payload.get("matched_definition_numbers", [])),
        reason=str(payload.get("reason", "")).strip()[:500],
    )


def _parse_contextual_result(
    response: str,
    senses: Sequence[ContextualSense],
) -> ContextualSenseRating:
    """Parse and normalize a contextual sense-rating JSON response."""
    payload = json.loads(_extract_json_object(response))
    if not isinstance(payload, dict):
        raise ValueError("contextual sense response must be a JSON object")
    decision = str(payload.get("decision", "reject")).strip().lower()
    if decision not in {"accept", "maybe", "reject"}:
        decision = "reject"
    allowed = {sense.index for sense in senses}
    matched = _sense_indices(payload.get("matched_sense_indices", []), allowed)
    best = _best_sense_index(payload.get("best_sense_index"), allowed)
    if best is not None and best not in matched:
        matched = tuple([*matched, best])
    if decision == "accept" and not matched:
        decision = "maybe"
    return ContextualSenseRating(
        decision=decision,
        confidence=_clamp_float(payload.get("confidence", 0.0)),
        sense_score=_clamp_float(payload.get("sense_score", 0.0)),
        pos_score=_clamp_float(payload.get("pos_score", 0.0)),
        usefulness_score=_clamp_float(payload.get("usefulness_score", 0.0)),
        contextual_meaning_en=str(payload.get("contextual_meaning_en", "")).strip()[:300],
        matched_sense_indices=matched,
        best_sense_index=best,
        reason=str(payload.get("reason", "")).strip()[:700],
    )


def _extract_json_object(text: str) -> str:
    """Return the first JSON object from a model response."""
    stripped = re.sub(r"<think>.*?</think>", "", text.strip(), flags=re.I | re.S).strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
    match = re.search(r"\{.*\}", stripped, re.S)
    if not match:
        raise ValueError(f"LLM response did not contain JSON: {text[:200]}")
    return match.group(0)


def _clamp_float(value: object) -> float:
    """Return a float clamped to 0.0-1.0."""
    if not isinstance(value, (str, int, float)):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def _definition_numbers(value: object) -> tuple[int, ...]:
    """Return positive definition numbers from a model response field."""
    if not isinstance(value, list):
        return ()
    numbers: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number > 0 and number not in numbers:
            numbers.append(number)
    return tuple(numbers)


def _sense_indices(value: object, allowed: set[int]) -> tuple[int, ...]:
    """Return allowed positive sense indices from a model response field."""
    if not isinstance(value, list):
        return ()
    numbers: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number in allowed and number not in numbers:
            numbers.append(number)
    return tuple(numbers)


def _best_sense_index(value: object, allowed: set[int]) -> int | None:
    """Return a valid best sense index or None."""
    if value is None:
        return None
    if not isinstance(value, (str, int, float)):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number in allowed else None
