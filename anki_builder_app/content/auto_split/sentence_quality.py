"""Frozen, model-free sentence gates and optional display translation safety."""

from __future__ import annotations

from .identity import (
    has_control_or_surrogate,
    json_string_payload_length,
    normalize_identity_text,
)
from .models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitSentenceQualityDecision,
)


_SENTENCE_ENDINGS = frozenset("。！？!?；;")


def evaluate_sentence_quality(
    candidate: AutoSplitCorpusCandidate,
) -> AutoSplitSentenceQualityDecision:
    """Apply the stable local quality checks before semantic review."""

    sentence = candidate.sentence.strip()
    target = candidate.matched_target.strip()
    if (
        not sentence
        or not target
        or json_string_payload_length(candidate.sentence) > 500
        or json_string_payload_length(candidate.matched_target) > 128
        or has_control_or_surrogate(candidate.sentence)
        or has_control_or_surrogate(candidate.matched_target)
        or not sentence.endswith(tuple(_SENTENCE_ENDINGS))
    ):
        return AutoSplitSentenceQualityDecision(
            accepted=False,
            reason_code=AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED,
        )
    if normalize_identity_text(target) not in normalize_identity_text(sentence):
        return AutoSplitSentenceQualityDecision(
            accepted=False,
            reason_code=AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED,
        )
    return AutoSplitSentenceQualityDecision(
        accepted=True,
        gate_codes=(AutoSplitGateCode.SENTENCE_COMPLETE,),
    )


def safe_display_translation(value: str) -> str:
    """Return a bounded optional translation, or blank unsafe display data."""

    cleaned = value.strip()
    if (
        not cleaned
        or json_string_payload_length(value) > 1_000
        or has_control_or_surrogate(value)
    ):
        return ""
    return cleaned
