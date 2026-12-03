"""Local, deterministic Auto-Split request eligibility."""

from __future__ import annotations

from .identity import (
    has_control_or_surrogate,
    is_sense_identity,
    json_string_payload_length,
    sense_identity,
)
from .models import AutoSplitReasonCode, AutoSplitRequest
from .policy_release import AutoSplitPolicyRelease


def request_eligibility_reason(
    request: AutoSplitRequest,
    release: AutoSplitPolicyRelease,
) -> AutoSplitReasonCode | None:
    """Return the first stable reason that excludes a request."""

    if request.language_pack_id.strip().casefold() != "chinese":
        return AutoSplitReasonCode.NOT_CHINESE
    if not _bounded_text(request.term, minimum=1, maximum=128):
        return AutoSplitReasonCode.INVALID_REQUEST
    if not _bounded_text(request.primary, minimum=0, maximum=128):
        return AutoSplitReasonCode.INVALID_REQUEST
    if not _bounded_text(request.secondary, minimum=0, maximum=128):
        return AutoSplitReasonCode.INVALID_REQUEST
    if request.alternate_form_patch:
        return AutoSplitReasonCode.ALTERNATE_FORM_PATCH
    if not (
        release.minimum_reviewed_senses
        <= len(request.senses)
        <= release.maximum_reviewed_senses
    ):
        return AutoSplitReasonCode.NOT_MULTI_SENSE
    if not _bounded_text(request.language_pack_id, minimum=1, maximum=100):
        return AutoSplitReasonCode.INVALID_REQUEST
    if not _bounded_text(request.card_template_id, minimum=1, maximum=100):
        return AutoSplitReasonCode.INVALID_REQUEST
    if any(
        sense.part_of_speech.strip().casefold() == "character"
        for sense in request.senses
    ):
        return AutoSplitReasonCode.CHARACTER_POS_DISABLED
    if any(
        not _bounded_text(sense.part_of_speech, minimum=1, maximum=100)
        or not _bounded_text(
            sense.definition,
            minimum=1,
            maximum=release.maximum_definition_characters,
        )
        or not _bounded_text(sense.pronunciation, minimum=0, maximum=256)
        for sense in request.senses
    ):
        return AutoSplitReasonCode.INVALID_REQUEST
    identities = tuple(sense.sense_id for sense in request.senses)
    if len(set(identities)) != len(identities):
        return AutoSplitReasonCode.DUPLICATE_SENSE_IDENTITY
    if any(not is_sense_identity(identity) for identity in identities):
        return AutoSplitReasonCode.INVALID_REQUEST
    expected = tuple(
        sense_identity(
            term=request.term,
            part_of_speech=sense.part_of_speech,
            definition=sense.definition,
            pronunciation=sense.pronunciation,
        )
        for sense in request.senses
    )
    if identities != expected:
        return AutoSplitReasonCode.INVALID_REQUEST
    return None


def _bounded_text(value: str, *, minimum: int, maximum: int) -> bool:
    stripped = value.strip()
    return (
        minimum <= json_string_payload_length(stripped)
        and json_string_payload_length(value) <= maximum
        and not has_control_or_surrogate(value)
    )
