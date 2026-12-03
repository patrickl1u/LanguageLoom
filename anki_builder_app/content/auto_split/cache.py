"""Bounded profile-scoped persistence for validated Auto-Split outcomes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from threading import Lock
from typing import Mapping

from anki_builder_app.persistence.json_cache import LockedJsonCache

from .identity import normalize_identity_text
from .models import (
    AUTO_SPLIT_CONTENT_ABSTENTION_REASONS,
    AutoSplitExampleSuggestion,
    AutoSplitGateCode,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
    AutoSplitReviewCandidate,
    AutoSplitRequest,
    AutoSplitSenseAbstention,
)
from .policy_release import AutoSplitPolicyRelease


CACHEABLE_ABSTENTION_REASONS = AUTO_SPLIT_CONTENT_ABSTENTION_REASONS


def auto_split_cache_key(
    request: AutoSplitRequest,
    *,
    profile_id: str,
    release: AutoSplitPolicyRelease,
    example_difficulty: str = "advanced",
) -> str:
    """Return an opaque digest over request and every policy identity."""

    payload = {
        "request": {
            "term": normalize_identity_text(request.term),
            "primary": normalize_identity_text(request.primary),
            "secondary": normalize_identity_text(request.secondary),
            "language_pack_id": request.language_pack_id,
            "card_template_id": request.card_template_id,
            "alternate_form_patch": request.alternate_form_patch,
            "senses": [
                {
                    "sense_id": sense.sense_id,
                    "part_of_speech": normalize_identity_text(
                        sense.part_of_speech
                    ),
                    "definition": normalize_identity_text(sense.definition),
                    "pronunciation": normalize_identity_text(
                        sense.pronunciation
                    ),
                    "preview_order": sense.preview_order,
                }
                for sense in request.senses
            ],
        },
        "profile_id": profile_id,
        "policy_version": release.policy_version,
        "model_digest": release.model_digest,
        "analyzer_identity": release.hanlp_analyzer_identity,
        "analyzer_artifact_sha256": release.hanlp_artifact_sha256,
        "corpus_release_id": release.corpus_release_id,
        "source_ids": release.source_ids,
        "max_results_per_source": release.max_results_per_source,
        "maximum_review_candidates_per_sense": (
            release.maximum_review_candidates_per_sense
        ),
        "maximum_manual_review_candidates_per_sense": (
            release.maximum_manual_review_candidates_per_sense
        ),
        "cache_schema_version": release.cache_schema_version,
    }
    if example_difficulty != "advanced":
        payload["example_difficulty"] = example_difficulty
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def proposal_is_cacheable(proposal: AutoSplitProposal) -> bool:
    if proposal.status is AutoSplitProposalStatus.READY:
        return bool(proposal.suggestions) and all(
            abstention.reason_code in CACHEABLE_ABSTENTION_REASONS
            for abstention in proposal.abstentions
        )
    if proposal.status is not AutoSplitProposalStatus.ABSTAINED:
        return False
    return bool(proposal.abstentions) and all(
        abstention.reason_code in CACHEABLE_ABSTENTION_REASONS
        for abstention in proposal.abstentions
    )


class JsonAutoSplitProposalCache:
    """Store only structured validated proposals in one bounded JSON object."""

    def __init__(self, path: Path, *, max_entries: int) -> None:
        if max_entries < 1:
            raise ValueError("Auto-Split max_entries must be positive")
        self.max_entries = max_entries
        self._cache = LockedJsonCache[dict[str, object]](
            path,
            normalize=_normalize_entries,
        )

    def get(self, key: str) -> AutoSplitProposal | None:
        found, value = self._cache.lookup(key)
        if not found or value is None:
            return None
        return _proposal_from_json(value)

    def put(self, key: str, proposal: AutoSplitProposal) -> None:
        if not proposal_is_cacheable(proposal):
            raise ValueError("proposal outcome is not cacheable")
        self._cache.put_bounded(
            key,
            _proposal_to_json(replace(proposal, cache_hit=False)),
            max_entries=self.max_entries,
        )


class AutoSplitCacheRegistry:
    """Own one cache instance per canonical profile path."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._caches: dict[Path, JsonAutoSplitProposalCache] = {}

    def for_path(self, path: Path, *, max_entries: int) -> JsonAutoSplitProposalCache:
        canonical = path.resolve()
        with self._lock:
            cache = self._caches.get(canonical)
            if cache is None:
                cache = JsonAutoSplitProposalCache(canonical, max_entries=max_entries)
                self._caches[canonical] = cache
            elif cache.max_entries != max_entries:
                raise ValueError("Auto-Split cache path has conflicting bounds")
            return cache


def _normalize_entries(value: object) -> dict[str, dict[str, object]]:
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): dict(entry)
        for key, entry in value.items()
        if isinstance(key, str)
        and isinstance(entry, Mapping)
        and _proposal_from_json(entry) is not None
    }


def _proposal_to_json(proposal: AutoSplitProposal) -> dict[str, object]:
    return {
        "status": proposal.status.value,
        "suggestions": [
            {
                "sense_id": suggestion.sense_id,
                "sentence": suggestion.sentence,
                "translation": suggestion.translation,
                "source_id": suggestion.source_id,
                "source_label": suggestion.source_label,
                "source_ref": suggestion.source_ref,
                "example_source": suggestion.example_source,
                "example_flag": suggestion.example_flag,
                "matched_target": suggestion.matched_target,
                "gate_codes": [gate.value for gate in suggestion.gate_codes],
            }
            for suggestion in proposal.suggestions
        ],
        "abstentions": [
            {
                "sense_id": abstention.sense_id,
                "reason_code": abstention.reason_code.value,
                "review_candidates": [
                    {
                        "sentence": candidate.sentence,
                        "translation": candidate.translation,
                        "source_id": candidate.source_id,
                        "source_label": candidate.source_label,
                        "source_ref": candidate.source_ref,
                        "example_source": candidate.example_source,
                        "example_flag": candidate.example_flag,
                        "matched_target": candidate.matched_target,
                        "candidate_rank": candidate.candidate_rank,
                        "reason_code": candidate.reason_code.value,
                    }
                    for candidate in abstention.review_candidates
                ],
            }
            for abstention in proposal.abstentions
        ],
        "policy_version": proposal.policy_version,
        "model_name": proposal.model_name,
        "model_digest": proposal.model_digest,
        "analyzer_identity": proposal.analyzer_identity,
        "analyzer_artifact_sha256": proposal.analyzer_artifact_sha256,
        "corpus_release_id": proposal.corpus_release_id,
        "cache_hit": False,
    }


def _proposal_from_json(value: Mapping[str, object]) -> AutoSplitProposal | None:
    try:
        suggestions_value = value["suggestions"]
        abstentions_value = value["abstentions"]
        if not isinstance(suggestions_value, list) or not isinstance(
            abstentions_value, list
        ):
            return None
        suggestions = tuple(_suggestion_from_json(item) for item in suggestions_value)
        abstentions = tuple(_abstention_from_json(item) for item in abstentions_value)
        if any(item is None for item in (*suggestions, *abstentions)):
            return None
        status = _string_field(value, "status")
        return AutoSplitProposal(
            status=AutoSplitProposalStatus(status),
            suggestions=tuple(item for item in suggestions if item is not None),
            abstentions=tuple(item for item in abstentions if item is not None),
            policy_version=_string_field(value, "policy_version"),
            model_name=_string_field(value, "model_name"),
            model_digest=_string_field(value, "model_digest"),
            analyzer_identity=_string_field(value, "analyzer_identity"),
            analyzer_artifact_sha256=_string_field(
                value, "analyzer_artifact_sha256"
            ),
            corpus_release_id=_string_field(value, "corpus_release_id"),
            cache_hit=False,
        )
    except (KeyError, TypeError, ValueError):
        return None


def _suggestion_from_json(value: object) -> AutoSplitExampleSuggestion | None:
    if not isinstance(value, Mapping):
        return None
    try:
        raw_gates = value["gate_codes"]
        if not isinstance(raw_gates, list):
            return None
        return AutoSplitExampleSuggestion(
            sense_id=_string_field(value, "sense_id"),
            sentence=_string_field(value, "sentence"),
            translation=_string_field(value, "translation"),
            source_id=_string_field(value, "source_id"),
            source_label=_string_field(value, "source_label"),
            source_ref=_string_field(value, "source_ref"),
            example_source=_string_field(value, "example_source"),
            example_flag=_string_field(value, "example_flag"),
            matched_target=_string_field(value, "matched_target"),
            gate_codes=tuple(
                AutoSplitGateCode(gate) if isinstance(gate, str) else _invalid()
                for gate in raw_gates
            ),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _abstention_from_json(value: object) -> AutoSplitSenseAbstention | None:
    if not isinstance(value, Mapping):
        return None
    try:
        raw_candidates = value.get("review_candidates", [])
        if not isinstance(raw_candidates, list):
            return None
        review_candidates = tuple(
            _review_candidate_from_json(candidate) for candidate in raw_candidates
        )
        if any(candidate is None for candidate in review_candidates):
            return None
        return AutoSplitSenseAbstention(
            sense_id=_string_field(value, "sense_id"),
            reason_code=AutoSplitReasonCode(_string_field(value, "reason_code")),
            review_candidates=tuple(
                candidate
                for candidate in review_candidates
                if candidate is not None
            ),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _review_candidate_from_json(value: object) -> AutoSplitReviewCandidate | None:
    if not isinstance(value, Mapping):
        return None
    try:
        candidate_rank = value["candidate_rank"]
        if type(candidate_rank) is not int:
            return None
        return AutoSplitReviewCandidate(
            sentence=_string_field(value, "sentence"),
            translation=_string_field(value, "translation"),
            source_id=_string_field(value, "source_id"),
            source_label=_string_field(value, "source_label"),
            source_ref=_string_field(value, "source_ref"),
            example_source=_string_field(value, "example_source"),
            example_flag=_string_field(value, "example_flag"),
            matched_target=_string_field(value, "matched_target"),
            candidate_rank=candidate_rank,
            reason_code=AutoSplitReasonCode(_string_field(value, "reason_code")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _string_field(value: Mapping[str, object], field: str) -> str:
    found = value[field]
    if not isinstance(found, str):
        raise TypeError(f"Auto-Split cache field {field} must be text")
    return found


def _invalid() -> AutoSplitGateCode:
    raise TypeError("Auto-Split cache gate must be text")
