"""Frozen target-boundary and part-of-speech consensus policy."""

from __future__ import annotations

from .identity import normalize_identity_text
from .models import (
    AutoSplitCorpusCandidate,
    AutoSplitDeterministicDecision,
    AutoSplitGateCode,
    AutoSplitLinguisticAnalysis,
    AutoSplitReasonCode,
    AutoSplitSenseInput,
)


_POS_ALIASES = {
    "adjective": frozenset({"adjective", "adj", "jj", "va"}),
    "adverb": frozenset({"adverb", "adv", "rb", "ad"}),
    "noun": frozenset({"noun", "n", "nn", "nr", "nt", "nz"}),
    "verb": frozenset({"verb", "v", "vv", "ve", "vc"}),
}


class FrozenAutoSplitDeterministicPolicy:
    """Evaluate one already-produced linguistic analysis without I/O."""

    def screen(
        self,
        *,
        sense: AutoSplitSenseInput,
        candidate: AutoSplitCorpusCandidate,
        analysis: AutoSplitLinguisticAnalysis,
    ) -> AutoSplitDeterministicDecision:
        target = normalize_identity_text(candidate.matched_target)
        matching_tokens = tuple(
            token
            for token in analysis.tokens
            if normalize_identity_text(token.text) == target
        )
        if not target or not matching_tokens:
            return AutoSplitDeterministicDecision(
                accepted=False,
                matched_target=candidate.matched_target,
                reason_code=AutoSplitReasonCode.BOUNDARY_REJECTED,
            )
        expected = _canonical_pos(sense.part_of_speech)
        if expected and not any(
            _canonical_pos(token.part_of_speech) == expected
            for token in matching_tokens
        ):
            return AutoSplitDeterministicDecision(
                accepted=False,
                matched_target=candidate.matched_target,
                reason_code=AutoSplitReasonCode.POS_REJECTED,
            )
        return AutoSplitDeterministicDecision(
            accepted=True,
            matched_target=candidate.matched_target,
            gate_codes=(
                AutoSplitGateCode.TARGET_BOUNDARY_PASSED,
                AutoSplitGateCode.PART_OF_SPEECH_CONSENSUS_PASSED,
            ),
        )


def _canonical_pos(value: str) -> str:
    normalized = normalize_identity_text(value)
    for canonical, aliases in _POS_ALIASES.items():
        if normalized in aliases:
            return canonical
    return normalized
