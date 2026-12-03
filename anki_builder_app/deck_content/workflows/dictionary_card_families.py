"""Explicit, profile-scoped compatibility for legacy Kaikki card families."""

from collections import defaultdict
from collections.abc import Iterable, Mapping

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.schema import legacy_note_key
from anki_builder_app.deck_content.sense_split import (
    canonical_note_key_identity,
    split_family_base_key,
)
from anki_builder_app.libs.anki_connect import ExistingNote


class DictionaryFamilyConflictError(AnkiConflictError):
    """A legacy card cannot be assigned to a source group without review."""


FAMILY_CONFLICT_MESSAGE = (
    "An existing card could belong to more than one dictionary group. "
    "Nothing was saved. Use /edit and Rebuild to choose its group before adding. "
    "Similar sounds is still available."
)


def resolve_legacy_families(
    existing: Mapping[str, ExistingNote],
    candidate_bases: Iterable[str],
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Bind a legacy family only when one source group can own that reading.

    Callers supply every eligible reading, not only the current defaults. This
    function receives only the bounded index from their resolved study profile.
    Scoped and legacy keys never become globally equivalent.
    """

    candidates: dict[str, set[str]] = defaultdict(set)
    for raw in candidate_bases:
        base = canonical_note_key_identity(split_family_base_key(raw))
        candidates[canonical_note_key_identity(legacy_note_key(base))].add(base)
    stored: dict[str, str] = {}
    for key in existing:
        base = split_family_base_key(key)
        stored.setdefault(canonical_note_key_identity(base), base)
    bindings: list[tuple[str, str]] = []
    conflicts: set[str] = set()
    for legacy, groups in candidates.items():
        if legacy not in stored:
            continue
        if len(groups) != 1:
            conflicts.update(group for group in groups if group not in stored)
            continue
        group = next(iter(groups))
        if group not in stored:
            bindings.append((group, stored[legacy]))
    return tuple(sorted(bindings)), tuple(sorted(conflicts))
