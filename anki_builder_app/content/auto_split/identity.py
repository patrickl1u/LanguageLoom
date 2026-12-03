"""Versioned canonical identities for Auto-Split requests."""

from __future__ import annotations

from dataclasses import asdict
from enum import Enum
import hashlib
import json
import re
from typing import TYPE_CHECKING
import unicodedata

if TYPE_CHECKING:
    from .policy_release import AutoSplitPolicyRelease


_SENSE_ID_PATTERN = re.compile(r"sense-v1-[0-9a-f]{64}\Z")
_POLICY_RUNTIME_IDENTITY_SCHEMA = "auto-split-policy-runtime-identity-v1"


def normalize_identity_text(value: str) -> str:
    """Normalize one identity field without delimiter ambiguity."""

    normalized = unicodedata.normalize("NFKC", value)
    return " ".join(normalized.split()).casefold()


def json_string_payload_length(value: str) -> int:
    """Return the exact compact JSON character contribution of one string."""

    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(encoded) - 2


def sense_identity(
    *,
    term: str,
    part_of_speech: str,
    definition: str,
    pronunciation: str,
) -> str:
    """Return the full SHA-256 identity of one normalized sense."""

    payload = [
        "sense-v1",
        normalize_identity_text(term),
        normalize_identity_text(part_of_speech),
        normalize_identity_text(definition),
        normalize_identity_text(pronunciation),
    ]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sense-v1-{hashlib.sha256(encoded).hexdigest()}"


def is_sense_identity(value: str) -> bool:
    return _SENSE_ID_PATTERN.fullmatch(value) is not None


def policy_runtime_identity(release: AutoSplitPolicyRelease) -> str:
    """Bind runtime policy fields without the circular attestation fields."""

    payload = asdict(release)
    payload.pop("attested")
    payload.pop("evidence_digests")
    encoded = json.dumps(
        {
            "schema_version": _POLICY_RUNTIME_IDENTITY_SCHEMA,
            "release": _json_identity_value(payload),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _json_identity_value(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {
            str(key): _json_identity_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_json_identity_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"unsupported policy identity value: {type(value).__name__}")


def normalize_sentence(value: str) -> str:
    """Return the comparison key used for sibling-sentence uniqueness."""

    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(normalized.split())


def has_control_or_surrogate(value: str) -> bool:
    return any(
        unicodedata.category(character) in {"Cc", "Cs"}
        for character in value
    )
