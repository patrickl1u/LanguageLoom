"""Read-only inventory of a stable copied Anki collection."""

from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import stat
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeGuard, cast


COLLECTION_SNAPSHOT_FILENAME = "collection.anki2"
MAX_COLLECTION_SNAPSHOT_BYTES = 2 * 1024 * 1024 * 1024
MAX_ANKI_IDENTIFIER = (1 << 63) - 1
DEFAULT_TARGETED_EXISTING_NOTE_LIMIT = 128
_LEGACY_SCHEMA_VERSIONS = frozenset({11, 14})
_NORMALIZED_SCHEMA_VERSIONS = frozenset({15, 16, 17, 18})

_BASE_SCHEMA = {
    "col": {
        "id": ("INTEGER", 1),
        "ver": ("INTEGER", 0),
        "models": ("TEXT", 0),
        "decks": ("TEXT", 0),
        "dconf": ("TEXT", 0),
    },
    "notes": {
        "id": ("INTEGER", 1),
        "mid": ("INTEGER", 0),
        "tags": ("TEXT", 0),
        "flds": ("TEXT", 0),
    },
    "cards": {
        "id": ("INTEGER", 1),
        "nid": ("INTEGER", 0),
        "did": ("INTEGER", 0),
        "ord": ("INTEGER", 0),
        "type": ("INTEGER", 0),
        "queue": ("INTEGER", 0),
        "due": ("INTEGER", 0),
        "ivl": ("INTEGER", 0),
        "factor": ("INTEGER", 0),
        "reps": ("INTEGER", 0),
        "lapses": ("INTEGER", 0),
        "left": ("INTEGER", 0),
        "odue": ("INTEGER", 0),
        "odid": ("INTEGER", 0),
        "flags": ("INTEGER", 0),
        "data": ("TEXT", 0),
    },
}
_NORMALIZED_SCHEMA = {
    "decks": {
        "id": ("INTEGER", 1),
        "name": ("TEXT", 0),
        "common": ("BLOB", 0),
        "kind": ("BLOB", 0),
    },
    "notetypes": {
        "id": ("INTEGER", 1),
        "name": ("TEXT", 0),
        "config": ("BLOB", 0),
    },
    "fields": {
        "ntid": ("INTEGER", 1),
        "ord": ("INTEGER", 2),
        "name": ("TEXT", 0),
        "config": ("BLOB", 0),
    },
    "templates": {
        "ntid": ("INTEGER", 1),
        "ord": ("INTEGER", 2),
        "name": ("TEXT", 0),
        "config": ("BLOB", 0),
    },
    "deck_config": {
        "id": ("INTEGER", 1),
        "name": ("TEXT", 0),
        "config": ("BLOB", 0),
    },
}


@dataclass(frozen=True, slots=True)
class ProfileRecoverySnapshotInventory:
    """Bounded-memory counts and digests from one stable collection copy."""

    note_count: int
    note_ids_sha256: str
    card_count: int
    card_ids_sha256: str
    target_card_count: int
    target_card_ids_sha256: str
    target_deck_present: bool
    target_model_present: bool
    note_content_sha256: str
    card_state_sha256: str
    model_definitions_sha256: str
    deck_definitions_sha256: str


@dataclass(frozen=True, slots=True)
class ProfileReleaseSnapshotAudit:
    """Content-free release risks from one production-shaped deck snapshot."""

    collection_size: int
    collection_sha256: str
    inventory: ProfileRecoverySnapshotInventory
    model_note_count: int
    target_model_note_count: int
    target_model_card_count: int
    other_model_target_note_count: int
    notes_without_cards: int
    model_notes_outside_target: int
    active_note_count: int
    suspended_note_count: int
    mixed_note_count: int
    blank_note_key_count: int
    unique_note_key_count: int
    duplicate_note_key_count: int
    duplicate_note_count: int
    canonical_collision_count: int
    canonical_collision_variant_count: int
    split_note_key_count: int
    split_family_count: int
    family_count: int
    max_family_size: int
    max_targeted_lookup_term_count: int
    max_targeted_lookup_note_count: int
    queue_counts: tuple[tuple[int, int], ...]
    note_key_set_sha256: str
    blocker_codes: tuple[str, ...]

    @property
    def release_ready(self) -> bool:
        return not self.blocker_codes

    def payload(self) -> dict[str, object]:
        inventory = self.inventory
        return {
            "schema_version": 1,
            "release_ready": self.release_ready,
            "blocker_codes": list(self.blocker_codes),
            "collection": {
                "size": self.collection_size,
                "sha256": self.collection_sha256,
                "note_count": inventory.note_count,
                "note_ids_sha256": inventory.note_ids_sha256,
                "card_count": inventory.card_count,
                "card_ids_sha256": inventory.card_ids_sha256,
                "target_card_count": inventory.target_card_count,
                "target_card_ids_sha256": inventory.target_card_ids_sha256,
                "target_deck_present": inventory.target_deck_present,
                "target_model_present": inventory.target_model_present,
                "note_content_sha256": inventory.note_content_sha256,
                "card_state_sha256": inventory.card_state_sha256,
                "model_definitions_sha256": inventory.model_definitions_sha256,
                "deck_definitions_sha256": inventory.deck_definitions_sha256,
            },
            "target": {
                "model_note_count": self.model_note_count,
                "target_model_note_count": self.target_model_note_count,
                "target_model_card_count": self.target_model_card_count,
                "other_model_target_note_count": (
                    self.other_model_target_note_count
                ),
                "notes_without_cards": self.notes_without_cards,
                "model_notes_outside_target": self.model_notes_outside_target,
            },
            "card_states": {
                "active_note_count": self.active_note_count,
                "suspended_note_count": self.suspended_note_count,
                "mixed_note_count": self.mixed_note_count,
                "queue_counts": [
                    {"queue": queue, "count": count}
                    for queue, count in self.queue_counts
                ],
            },
            "note_keys": {
                "blank_count": self.blank_note_key_count,
                "unique_count": self.unique_note_key_count,
                "duplicate_key_count": self.duplicate_note_key_count,
                "duplicate_note_count": self.duplicate_note_count,
                "canonical_collision_count": self.canonical_collision_count,
                "canonical_collision_variant_count": (
                    self.canonical_collision_variant_count
                ),
                "split_note_key_count": self.split_note_key_count,
                "split_family_count": self.split_family_count,
                "family_count": self.family_count,
                "max_family_size": self.max_family_size,
                "max_targeted_lookup_term_count": (
                    self.max_targeted_lookup_term_count
                ),
                "max_targeted_lookup_note_count": (
                    self.max_targeted_lookup_note_count
                ),
                "set_sha256": self.note_key_set_sha256,
            },
        }


class ProfileRecoverySnapshotReader(Protocol):
    """Port for inspecting one copied Anki collection without opening Anki."""

    def read(
        self,
        snapshot_path: Path,
        *,
        target_deck_name: str,
        target_model_name: str,
    ) -> ProfileRecoverySnapshotInventory: ...


class _HashDigest(Protocol):
    def update(self, data: bytes, /) -> None: ...

    def hexdigest(self) -> str: ...


class SqliteProfileRecoverySnapshotReader:
    """Inspect a canonical legacy or normalized Anki SQLite schema read-only."""

    def read(
        self,
        snapshot_path: Path,
        *,
        target_deck_name: str,
        target_model_name: str,
    ) -> ProfileRecoverySnapshotInventory:
        path = _safe_snapshot_path(snapshot_path)
        deck_name = _validated_name(target_deck_name, label="target deck")
        model_name = _validated_name(target_model_name, label="target model")
        uri = f"{path.as_uri()}?mode=ro&immutable=1"
        try:
            with closing(
                sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30.0)
            ) as connection:
                connection.create_collation("unicase", _reject_anki_unicase_use)
                connection.execute("PRAGMA query_only = ON")
                connection.execute("BEGIN")
                _require_projection_schema(connection, _BASE_SCHEMA)
                col = connection.execute(
                    "SELECT id, ver, decks, models, dconf FROM col ORDER BY id LIMIT 2"
                ).fetchall()
                if len(col) != 1 or not _is_positive_int(col[0][0]):
                    raise RuntimeError("Anki collection metadata row is invalid")
                schema_version = col[0][1]
                if (
                    col[0][0] != 1
                    or not _is_positive_int(schema_version)
                    or schema_version
                    not in _LEGACY_SCHEMA_VERSIONS | _NORMALIZED_SCHEMA_VERSIONS
                ):
                    raise RuntimeError("Anki collection schema version is invalid")

                table_names = _table_names(connection)
                has_decks = "decks" in table_names
                has_notetypes = "notetypes" in table_names
                normalized = schema_version in _NORMALIZED_SCHEMA_VERSIONS
                if has_decks != has_notetypes or normalized != (
                    has_decks and has_notetypes
                ):
                    raise RuntimeError("Anki collection metadata schema is incomplete")
                if normalized:
                    _require_projection_schema(connection, _NORMALIZED_SCHEMA)
                    if col[0][2] != "" or col[0][3] != "" or col[0][4] != "":
                        raise RuntimeError(
                            "normalized Anki collection metadata is not canonical"
                        )
                    decks = _normalized_decks(connection)
                    models = _normalized_models(connection)
                    (
                        model_definitions_sha256,
                        model_field_counts,
                    ) = _normalized_model_definitions_sha256(connection)
                    deck_definitions_sha256 = _normalized_deck_definitions_sha256(
                        connection
                    )
                else:
                    deck_items = _legacy_items(col[0][2], label="deck")
                    model_items = _legacy_items(col[0][3], label="model")
                    deck_config_items = _legacy_items(
                        col[0][4],
                        label="deck config",
                    )
                    _validate_legacy_definitions(
                        decks=deck_items,
                        models=model_items,
                        deck_configs=deck_config_items,
                    )
                    decks = {
                        identifier: str(item["name"])
                        for identifier, item in deck_items.items()
                    }
                    models = {
                        identifier: str(item["name"])
                        for identifier, item in model_items.items()
                    }
                    model_definitions_sha256 = _canonical_sha256(
                        list(model_items.values())
                    )
                    model_field_counts = _legacy_model_field_counts(model_items)
                    deck_definitions_sha256 = _canonical_sha256(
                        {
                            "configs": list(deck_config_items.values()),
                            "decks": list(deck_items.values()),
                        }
                    )

                note_inventory = _note_inventory(
                    connection.execute(
                        "SELECT id, mid, tags, flds FROM notes ORDER BY id"
                    ),
                    model_field_counts=model_field_counts,
                )
                if (
                    connection.execute(
                        "SELECT 1 FROM cards "
                        "LEFT JOIN notes ON notes.id = cards.nid "
                        "WHERE notes.id IS NULL LIMIT 1"
                    ).fetchone()
                    is not None
                ):
                    raise RuntimeError(
                        "Anki collection card references an unknown note"
                    )
                target_deck_ids = _target_deck_ids(decks, deck_name)
                card_inventory = _card_inventory(
                    connection.execute(
                        "SELECT id, nid, did, ord, type, queue, due, ivl, factor, "
                        "reps, lapses, left, odue, odid, flags, data "
                        "FROM cards ORDER BY id"
                    ),
                    deck_ids=frozenset(decks),
                    target_deck_ids=target_deck_ids,
                )
                _require_consumed_table_integrity(connection)
                connection.rollback()
        except sqlite3.Error as exc:
            raise RuntimeError(
                "Anki collection snapshot is invalid or unreadable"
            ) from exc

        return ProfileRecoverySnapshotInventory(
            note_count=note_inventory.count,
            note_ids_sha256=note_inventory.ids_sha256,
            card_count=card_inventory.count,
            card_ids_sha256=card_inventory.ids_sha256,
            target_card_count=card_inventory.target_count,
            target_card_ids_sha256=card_inventory.target_ids_sha256,
            target_deck_present=deck_name in set(decks.values()),
            target_model_present=model_name in set(models.values()),
            note_content_sha256=note_inventory.content_sha256,
            card_state_sha256=card_inventory.state_sha256,
            model_definitions_sha256=model_definitions_sha256,
            deck_definitions_sha256=deck_definitions_sha256,
        )


class SqliteProfileReleaseSnapshotAuditor:
    """Audit one immutable copy against interactive add-card invariants."""

    def __init__(
        self,
        *,
        snapshot_reader: ProfileRecoverySnapshotReader | None = None,
        targeted_existing_note_limit: int = DEFAULT_TARGETED_EXISTING_NOTE_LIMIT,
    ) -> None:
        if targeted_existing_note_limit <= 0:
            raise ValueError("targeted existing-note limit must be positive")
        self._snapshot_reader = snapshot_reader or SqliteProfileRecoverySnapshotReader()
        self._targeted_existing_note_limit = targeted_existing_note_limit

    def audit(
        self,
        snapshot_path: Path,
        *,
        target_deck_name: str,
        target_model_name: str,
        note_key_field: str,
    ) -> ProfileReleaseSnapshotAudit:
        path = _safe_snapshot_path(snapshot_path)
        deck_name = _validated_name(target_deck_name, label="target deck")
        model_name = _validated_name(target_model_name, label="target model")
        key_field = _validated_name(note_key_field, label="note key field")
        before_identity, collection_sha256 = _snapshot_file_identity(path)
        inventory = self._snapshot_reader.read(
            path,
            target_deck_name=deck_name,
            target_model_name=model_name,
        )
        if not inventory.target_deck_present:
            raise RuntimeError("target deck is absent from the release snapshot")
        if not inventory.target_model_present:
            raise RuntimeError("target model is absent from the release snapshot")

        uri = f"{path.as_uri()}?mode=ro&immutable=1"
        try:
            with closing(
                sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30.0)
            ) as connection:
                connection.create_collation("unicase", _reject_anki_unicase_use)
                connection.execute("PRAGMA query_only = ON")
                connection.execute("BEGIN")
                decks = _normalized_decks(connection)
                models = _normalized_models(connection)
                target_deck_ids = _target_deck_ids(decks, deck_name)
                model_id = next(
                    identifier
                    for identifier, observed_name in models.items()
                    if observed_name == model_name
                )
                field_rows = connection.execute(
                    "SELECT ord, name FROM fields WHERE ntid = ? ORDER BY ord",
                    (model_id,),
                ).fetchall()
                field_names = tuple(str(row[1]) for row in field_rows)
                if field_names.count(key_field) != 1:
                    raise RuntimeError(
                        "target model does not have exactly one note key field"
                    )
                note_key_ordinal = field_names.index(key_field)
                note_rows = connection.execute(
                    "SELECT id, flds FROM notes WHERE mid = ? ORDER BY id",
                    (model_id,),
                ).fetchall()
                card_rows = connection.execute(
                    "SELECT cards.id, cards.nid, cards.did, cards.queue, "
                    "cards.odid FROM cards "
                    "JOIN notes ON notes.id = cards.nid "
                    "WHERE notes.mid = ? ORDER BY cards.id",
                    (model_id,),
                ).fetchall()
                other_model_card_rows = connection.execute(
                    "SELECT cards.nid, cards.did, cards.odid FROM cards "
                    "JOIN notes ON notes.id = cards.nid "
                    "WHERE notes.mid <> ? ORDER BY cards.id",
                    (model_id,),
                ).fetchall()
                connection.rollback()
        except (sqlite3.Error, StopIteration) as exc:
            raise RuntimeError(
                "release snapshot target inventory is invalid or unreadable"
            ) from exc

        cards_by_note: dict[int, list[tuple[int, int, int, int, int]]] = defaultdict(
            list
        )
        for row in card_rows:
            card = _validated_release_card_row(row)
            cards_by_note[card[1]].append(card)

        note_keys: list[str] = []
        model_note_count = 0
        target_model_note_count = 0
        target_model_card_count = 0
        notes_without_cards = 0
        model_notes_outside_target = 0
        active_note_count = 0
        suspended_note_count = 0
        mixed_note_count = 0
        queue_counts: Counter[int] = Counter()
        for raw_note_id, raw_fields in note_rows:
            if not _is_positive_int(raw_note_id) or not isinstance(raw_fields, str):
                raise RuntimeError("release snapshot note row is invalid")
            model_note_count += 1
            values = raw_fields.split("\x1f")
            if len(values) != len(field_names):
                raise RuntimeError("release snapshot note field count is invalid")
            cards = cards_by_note.get(raw_note_id, [])
            if not cards:
                notes_without_cards += 1
            target_cards = [
                card
                for card in cards
                if _release_card_matches_target(card, target_deck_ids)
            ]
            if not target_cards:
                model_notes_outside_target += 1
                continue
            target_model_note_count += 1
            target_model_card_count += len(target_cards)
            note_keys.append(values[note_key_ordinal].strip())
            queues = tuple(card[3] for card in target_cards)
            queue_counts.update(queues)
            suspended = sum(queue == -1 for queue in queues)
            if suspended == 0:
                active_note_count += 1
            elif suspended == len(queues):
                suspended_note_count += 1
            else:
                mixed_note_count += 1

        other_model_target_note_ids = {
            int(row[0])
            for row in other_model_card_rows
            if _release_card_identity_matches_target(row, target_deck_ids)
        }
        key_counts = Counter(note_key for note_key in note_keys if note_key)
        blank_note_key_count = len(note_keys) - sum(key_counts.values())
        duplicate_note_key_count = sum(
            count > 1 for count in key_counts.values()
        )
        duplicate_note_count = sum(
            count - 1 for count in key_counts.values() if count > 1
        )

        from anki_builder_app.deck_content.sense_split import (
            canonical_note_key_identity,
            equivalent_base_note_keys,
            equivalent_sense_note_keys,
            split_family_base_key,
            split_sense_index,
        )
        from anki_builder_app.deck_content.schema import NOTE_KEY_SEPARATOR

        canonical_variants: dict[str, set[str]] = defaultdict(set)
        family_sizes: Counter[str] = Counter()
        keys_by_family: dict[str, list[str]] = defaultdict(list)
        strict_split_families: set[str] = set()
        split_note_key_count = 0
        for note_key in key_counts:
            canonical = canonical_note_key_identity(note_key)
            canonical_variants[canonical].add(note_key)
            family = canonical_note_key_identity(split_family_base_key(note_key))
            family_sizes[family] += key_counts[note_key]
            keys_by_family[family].append(note_key)
            if split_sense_index(note_key) is not None:
                split_note_key_count += key_counts[note_key]
                strict_split_families.add(family)
        canonical_collisions = tuple(
            variants
            for variants in canonical_variants.values()
            if len(variants) > 1
        )
        max_family_size = max(family_sizes.values(), default=0)
        max_targeted_lookup_term_count = 0
        max_targeted_lookup_note_count = 0
        for family_keys in keys_by_family.values():
            exact: list[str] = []
            prefixes: list[str] = []
            represented_bases: set[str] = set()
            for note_key in family_keys:
                exact.extend(equivalent_sense_note_keys(note_key))
                base = split_family_base_key(note_key)
                for equivalent_base in equivalent_base_note_keys(base):
                    if equivalent_base in represented_bases:
                        continue
                    represented_bases.add(equivalent_base)
                    exact.append(equivalent_base)
                    prefixes.append(
                        NOTE_KEY_SEPARATOR.join((equivalent_base, "s"))
                    )
            exact_keys = frozenset(exact)
            family_prefixes = tuple(dict.fromkeys(prefixes))
            max_targeted_lookup_term_count = max(
                max_targeted_lookup_term_count,
                len(exact_keys) + len(family_prefixes),
            )
            matched_note_count = sum(
                key_counts[candidate_key]
                for candidate_key in family_keys
                if candidate_key in exact_keys
                or any(
                    candidate_key.startswith(prefix)
                    for prefix in family_prefixes
                )
            )
            max_targeted_lookup_note_count = max(
                max_targeted_lookup_note_count,
                matched_note_count,
            )
        blocker_codes: list[str] = []
        for blocked, code in (
            (notes_without_cards > 0, "target_model_notes_without_cards"),
            (model_notes_outside_target > 0, "target_model_notes_outside_target"),
            (bool(other_model_target_note_ids), "other_model_notes_in_target"),
            (blank_note_key_count > 0, "blank_note_keys"),
            (duplicate_note_key_count > 0, "duplicate_note_keys"),
            (bool(canonical_collisions), "canonical_note_key_collisions"),
            (
                max_targeted_lookup_term_count > self._targeted_existing_note_limit,
                "note_key_family_exceeds_targeted_term_limit",
            ),
            (
                max_targeted_lookup_note_count > self._targeted_existing_note_limit,
                "note_key_family_exceeds_targeted_lookup_limit",
            ),
        ):
            if blocked:
                blocker_codes.append(code)

        after_identity, after_sha256 = _snapshot_file_identity(path)
        if after_identity != before_identity or after_sha256 != collection_sha256:
            raise RuntimeError("release snapshot changed while it was audited")
        return ProfileReleaseSnapshotAudit(
            collection_size=before_identity[2],
            collection_sha256=collection_sha256,
            inventory=inventory,
            model_note_count=model_note_count,
            target_model_note_count=target_model_note_count,
            target_model_card_count=target_model_card_count,
            other_model_target_note_count=len(other_model_target_note_ids),
            notes_without_cards=notes_without_cards,
            model_notes_outside_target=model_notes_outside_target,
            active_note_count=active_note_count,
            suspended_note_count=suspended_note_count,
            mixed_note_count=mixed_note_count,
            blank_note_key_count=blank_note_key_count,
            unique_note_key_count=len(key_counts),
            duplicate_note_key_count=duplicate_note_key_count,
            duplicate_note_count=duplicate_note_count,
            canonical_collision_count=len(canonical_collisions),
            canonical_collision_variant_count=sum(
                len(variants) - 1 for variants in canonical_collisions
            ),
            split_note_key_count=split_note_key_count,
            split_family_count=len(strict_split_families),
            family_count=len(family_sizes),
            max_family_size=max_family_size,
            max_targeted_lookup_term_count=max_targeted_lookup_term_count,
            max_targeted_lookup_note_count=max_targeted_lookup_note_count,
            queue_counts=tuple(sorted(queue_counts.items())),
            note_key_set_sha256=_canonical_sha256(sorted(key_counts)),
            blocker_codes=tuple(blocker_codes),
        )


def _safe_snapshot_path(path: Path) -> Path:
    if not path.is_absolute() or path.name != COLLECTION_SNAPSHOT_FILENAME:
        raise ValueError(
            "Anki collection snapshot must be an absolute collection.anki2 path"
        )
    candidate = path.absolute()
    try:
        resolved = candidate.resolve(strict=True)
        metadata = candidate.stat(follow_symlinks=False)
    except FileNotFoundError as exc:
        raise FileNotFoundError("Anki collection snapshot does not exist") from exc
    if resolved != candidate or not stat.S_ISREG(metadata.st_mode):
        raise ValueError("Anki collection snapshot must be a regular non-symlink file")
    if not 0 < metadata.st_size <= MAX_COLLECTION_SNAPSHOT_BYTES:
        raise ValueError("Anki collection snapshot size is invalid")
    return candidate


def _require_projection_schema(
    connection: sqlite3.Connection,
    expected: dict[str, dict[str, tuple[str, int]]],
) -> None:
    tables = _table_names(connection)
    for table, required_columns in expected.items():
        if table not in tables:
            raise RuntimeError(f"Anki collection {table} table is missing")
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
        columns = {str(row[1]): row for row in rows}
        for column, (declared_type, primary_key) in required_columns.items():
            row = columns.get(column)
            if (
                row is None
                or str(row[2]).upper() != declared_type
                or int(row[5]) != primary_key
            ):
                raise RuntimeError(
                    f"Anki collection {table}.{column} schema is invalid"
                )


def _table_names(connection: sqlite3.Connection) -> frozenset[str]:
    rows = connection.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
        """
    ).fetchall()
    return frozenset(str(row[0]) for row in rows)


def _require_consumed_table_integrity(connection: sqlite3.Connection) -> None:
    """Check the mutable card projections without loading Anki collations.

    Current normalized collections declare Anki's native ``unicase`` collation
    on definition and tag tables.  A standalone SQLite reader cannot safely
    reproduce that Rust collation, so a database-wide ``quick_check`` rejects
    healthy downloaded collections.  Definition tables are already read in
    full and structurally validated above.  These scoped checks retain b-tree
    and index integrity evidence for the collection rows that own note/card
    content and scheduling state while remaining independent of Anki runtime
    extensions.
    """

    for table in ("col", "notes", "cards"):
        result = connection.execute(f"PRAGMA quick_check('{table}')").fetchall()
        if result != [("ok",)]:
            raise RuntimeError(
                f"Anki collection {table} table failed integrity check"
            )


def _reject_anki_unicase_use(_left: str, _right: str) -> int:
    """Resolve Anki schemas but fail if a query actually compares this collation."""

    raise RuntimeError("standalone snapshot reader cannot compare Anki unicase text")


def _normalized_decks(connection: sqlite3.Connection) -> dict[int, str]:
    rows = connection.execute("SELECT id, name FROM decks ORDER BY id").fetchall()
    return _validated_name_rows(rows, label="deck", native_deck_names=True)


def _normalized_models(connection: sqlite3.Connection) -> dict[int, str]:
    rows = connection.execute("SELECT id, name FROM notetypes ORDER BY id").fetchall()
    return _validated_name_rows(rows, label="model", native_deck_names=False)


def _validated_name_rows(
    rows: Iterable[tuple[object, ...]],
    *,
    label: str,
    native_deck_names: bool,
) -> dict[int, str]:
    values: dict[int, str] = {}
    folded_names: set[str] = set()
    for row in rows:
        if len(row) != 2 or not _is_positive_int(row[0]):
            raise RuntimeError(f"Anki collection {label} metadata is invalid")
        identifier = int(row[0])
        name = _validated_name(row[1], label=label)
        if native_deck_names:
            name = _human_deck_name(name)
        if identifier in values or name.casefold() in folded_names:
            raise RuntimeError(f"Anki collection {label} metadata is duplicated")
        values[identifier] = name
        folded_names.add(name.casefold())
    return values


def _legacy_items(value: object, *, label: str) -> dict[int, dict[str, object]]:
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"legacy Anki collection {label} metadata is invalid")
    try:
        parsed = json.loads(
            value,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise RuntimeError(
            f"legacy Anki collection {label} metadata is invalid"
        ) from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"legacy Anki collection {label} metadata is invalid")

    items: dict[int, dict[str, object]] = {}
    for key, item in parsed.items():
        identifier = (
            int(key)
            if isinstance(key, str)
            and key.isascii()
            and key.isdecimal()
            and len(key) <= 19
            else None
        )
        if (
            identifier is None
            or str(identifier) != key
            or not _is_positive_int(identifier)
            or not isinstance(item, dict)
            or not {"id", "name"}.issubset(item)
            or item["id"] != identifier
        ):
            raise RuntimeError(f"legacy Anki collection {label} metadata is invalid")
        items[identifier] = item
    names = _validated_name_rows(
        ((item["id"], item["name"]) for item in items.values()),
        label=label,
        native_deck_names=False,
    )
    return {identifier: items[identifier] for identifier in sorted(names)}


def _validate_legacy_definitions(
    *,
    decks: dict[int, dict[str, object]],
    models: dict[int, dict[str, object]],
    deck_configs: dict[int, dict[str, object]],
) -> None:
    if not decks or not models or not deck_configs:
        raise RuntimeError("legacy Anki collection definitions are incomplete")
    for model in models.values():
        fields = model.get("flds")
        templates = model.get("tmpls")
        if (
            not isinstance(model.get("css"), str)
            or not isinstance(fields, list)
            or not fields
            or not isinstance(templates, list)
            or not templates
        ):
            raise RuntimeError("legacy Anki collection model metadata is incomplete")
        for field in fields:
            if (
                not isinstance(field, dict)
                or not isinstance(field.get("name"), str)
                or not field["name"]
                or not _is_nonnegative_int(field.get("ord"))
            ):
                raise RuntimeError(
                    "legacy Anki collection model field metadata is invalid"
                )
        for template in templates:
            if (
                not isinstance(template, dict)
                or not isinstance(template.get("name"), str)
                or not template["name"]
                or not _is_nonnegative_int(template.get("ord"))
                or not isinstance(template.get("qfmt"), str)
                or not isinstance(template.get("afmt"), str)
            ):
                raise RuntimeError(
                    "legacy Anki collection model template metadata is invalid"
                )
    for deck in decks.values():
        dynamic = deck.get("dyn") == 1
        config_id = deck.get("conf")
        if not dynamic and (
            not _is_positive_int(config_id) or config_id not in deck_configs
        ):
            raise RuntimeError("legacy Anki collection deck config is invalid")


def _legacy_model_field_counts(
    models: dict[int, dict[str, object]],
) -> dict[int, int]:
    counts: dict[int, int] = {}
    for model_id, model in models.items():
        fields = model.get("flds")
        if not isinstance(fields, list):
            raise RuntimeError("legacy Anki collection model metadata is incomplete")
        counts[model_id] = len(fields)
    return counts


def _normalized_model_definitions_sha256(
    connection: sqlite3.Connection,
) -> tuple[str, dict[int, int]]:
    notetype_rows = connection.execute(
        "SELECT id, name, config FROM notetypes ORDER BY id"
    ).fetchall()
    field_rows = connection.execute(
        "SELECT ntid, ord, name, config FROM fields ORDER BY ntid, ord"
    ).fetchall()
    template_rows = connection.execute(
        "SELECT ntid, ord, name, config FROM templates ORDER BY ntid, ord"
    ).fetchall()
    notetype_ids: set[int] = set()
    notetypes: list[dict[str, object]] = []
    for row in notetype_rows:
        if len(row) != 3 or not _is_positive_int(row[0]):
            raise RuntimeError("normalized Anki model definition is invalid")
        model_id = int(row[0])
        if model_id in notetype_ids:
            raise RuntimeError("normalized Anki model definition is duplicated")
        notetype_ids.add(model_id)
        notetypes.append(
            {
                "config": _blob_projection(row[2], label="model config"),
                "id": model_id,
                "name": _validated_name(row[1], label="model"),
            }
        )
    if not notetype_ids:
        raise RuntimeError("normalized Anki model definitions are empty")
    fields = _normalized_ordered_definitions(
        field_rows,
        model_ids=frozenset(notetype_ids),
        label="model field",
    )
    templates = _normalized_ordered_definitions(
        template_rows,
        model_ids=frozenset(notetype_ids),
        label="model template",
    )
    field_model_ids: set[int] = set()
    field_counts: dict[int, int] = {}
    for item in fields:
        raw_model_id = item["model_id"]
        if not _is_positive_int(raw_model_id):
            raise RuntimeError("normalized Anki model field definition is invalid")
        field_model_ids.add(raw_model_id)
        field_counts[raw_model_id] = field_counts.get(raw_model_id, 0) + 1
    template_model_ids: set[int] = set()
    for item in templates:
        raw_model_id = item["model_id"]
        if not _is_positive_int(raw_model_id):
            raise RuntimeError("normalized Anki model template definition is invalid")
        template_model_ids.add(raw_model_id)
    if field_model_ids != notetype_ids or template_model_ids != notetype_ids:
        raise RuntimeError("normalized Anki model definitions are incomplete")
    return (
        _canonical_sha256(
            {
                "fields": fields,
                "notetypes": notetypes,
                "templates": templates,
            }
        ),
        field_counts,
    )


def _normalized_ordered_definitions(
    rows: Iterable[tuple[object, ...]],
    *,
    model_ids: frozenset[int],
    label: str,
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    observed: set[tuple[int, int]] = set()
    for row in rows:
        if (
            len(row) != 4
            or not _is_positive_int(row[0])
            or row[0] not in model_ids
            or not _is_nonnegative_int(row[1])
        ):
            raise RuntimeError(f"normalized Anki {label} definition is invalid")
        key = (int(row[0]), int(row[1]))
        if key in observed:
            raise RuntimeError(f"normalized Anki {label} definition is duplicated")
        observed.add(key)
        result.append(
            {
                "config": _blob_projection(row[3], label=f"{label} config"),
                "model_id": key[0],
                "name": _validated_name(row[2], label=label),
                "ord": key[1],
            }
        )
    return result


def _normalized_deck_definitions_sha256(
    connection: sqlite3.Connection,
) -> str:
    deck_rows = connection.execute(
        "SELECT id, name, common, kind FROM decks ORDER BY id"
    ).fetchall()
    config_rows = connection.execute(
        "SELECT id, name, config FROM deck_config ORDER BY id"
    ).fetchall()
    decks: list[dict[str, object]] = []
    for row in deck_rows:
        if len(row) != 4 or not _is_positive_int(row[0]):
            raise RuntimeError("normalized Anki deck definition is invalid")
        decks.append(
            {
                "common": _blob_projection(row[2], label="deck common config"),
                "id": int(row[0]),
                "kind": _blob_projection(row[3], label="deck kind config"),
                "name": _validated_name(row[1], label="deck"),
            }
        )
    configs: list[dict[str, object]] = []
    for row in config_rows:
        if len(row) != 3 or not _is_positive_int(row[0]):
            raise RuntimeError("normalized Anki deck config definition is invalid")
        configs.append(
            {
                "config": _blob_projection(row[2], label="deck config"),
                "id": int(row[0]),
                "name": _validated_name(row[1], label="deck config"),
            }
        )
    if not decks or not configs:
        raise RuntimeError("normalized Anki deck definitions are incomplete")
    return _canonical_sha256({"configs": configs, "decks": decks})


@dataclass(frozen=True, slots=True)
class _NoteInventory:
    count: int
    ids_sha256: str
    content_sha256: str


@dataclass(frozen=True, slots=True)
class _CardInventory:
    count: int
    ids_sha256: str
    target_count: int
    target_ids_sha256: str
    state_sha256: str


def _note_inventory(
    rows: Iterable[tuple[object, ...]],
    *,
    model_field_counts: dict[int, int],
) -> _NoteInventory:
    ids_digest = _json_array_digest()
    content_digest = _json_array_digest()
    count = 0
    previous_id = 0
    for row in rows:
        if (
            len(row) != 4
            or not _is_positive_int(row[0])
            or not _is_positive_int(row[1])
            or row[1] not in model_field_counts
            or not isinstance(row[2], str)
            or not isinstance(row[3], str)
        ):
            raise RuntimeError("Anki collection note content is invalid")
        tags = row[2].split()
        if len(set(tags)) != len(tags):
            raise RuntimeError("Anki collection note tags are duplicated")
        fields = row[3].split("\x1f")
        if len(fields) != model_field_counts[int(row[1])]:
            raise RuntimeError(
                "Anki collection note field count does not match its model"
            )
        note_id = int(row[0])
        if note_id <= previous_id:
            raise RuntimeError("Anki collection identifier set is invalid")
        _append_json_array_item(ids_digest, note_id, item_count=count)
        _append_json_array_item(
            content_digest,
            {
                "fields": fields,
                "model_id": int(row[1]),
                "note_id": note_id,
                "tags": sorted(tags),
            },
            item_count=count,
        )
        previous_id = note_id
        count += 1
    return _NoteInventory(
        count=count,
        ids_sha256=_finish_json_array_digest(ids_digest),
        content_sha256=_finish_json_array_digest(content_digest),
    )


def _card_inventory(
    rows: Iterable[tuple[object, ...]],
    *,
    deck_ids: frozenset[int],
    target_deck_ids: frozenset[int],
) -> _CardInventory:
    ids_digest = _json_array_digest()
    target_ids_digest = _json_array_digest()
    state_digest = _json_array_digest()
    count = 0
    target_count = 0
    previous_id = 0
    for row in rows:
        if (
            len(row) != 16
            or not _is_positive_int(row[0])
            or not _is_positive_int(row[1])
            or not _is_positive_int(row[2])
            or row[2] not in deck_ids
            or not all(_is_signed_int(row[index]) for index in range(3, 13))
            or not _is_nonnegative_int(row[13])
            or (row[13] != 0 and row[13] not in deck_ids)
            or not _is_nonnegative_int(row[14])
            or not isinstance(row[15], str)
        ):
            raise RuntimeError("Anki collection card scheduling state is invalid")
        card_id = row[0]
        if card_id <= previous_id:
            raise RuntimeError("Anki collection identifier set is invalid")
        _append_json_array_item(ids_digest, card_id, item_count=count)
        if _card_matches_decks(row, target_deck_ids):
            _append_json_array_item(
                target_ids_digest,
                card_id,
                item_count=target_count,
            )
            target_count += 1
        _append_json_array_item(
            state_digest,
            {
                "card_id": card_id,
                "data": row[15],
                "deck_id": row[2],
                "due": cast(int, row[6]),
                "factor": cast(int, row[8]),
                "flags": row[14],
                "interval": cast(int, row[7]),
                "lapses": cast(int, row[10]),
                "left": cast(int, row[11]),
                "note_id": row[1],
                "ord": cast(int, row[3]),
                "original_deck_id": row[13],
                "original_due": cast(int, row[12]),
                "queue": cast(int, row[5]),
                "reps": cast(int, row[9]),
                "type": cast(int, row[4]),
            },
            item_count=count,
        )
        previous_id = card_id
        count += 1
    return _CardInventory(
        count=count,
        ids_sha256=_finish_json_array_digest(ids_digest),
        target_count=target_count,
        target_ids_sha256=_finish_json_array_digest(target_ids_digest),
        state_sha256=_finish_json_array_digest(state_digest),
    )


def _json_array_digest() -> _HashDigest:
    digest = hashlib.sha256()
    digest.update(b"[")
    return digest


def _append_json_array_item(
    digest: _HashDigest,
    value: object,
    *,
    item_count: int,
) -> None:
    if item_count:
        digest.update(b",")
    digest.update(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def _finish_json_array_digest(digest: _HashDigest) -> str:
    digest.update(b"]")
    return digest.hexdigest()


def _blob_projection(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, bytes):
        raise RuntimeError(f"normalized Anki {label} is invalid")
    return {
        "bytes": len(value),
        "sha256": hashlib.sha256(value).hexdigest(),
    }


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-standard JSON constant: {value}")


def _validated_name(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 1024
        or "\x00" in value
    ):
        raise RuntimeError(f"Anki collection {label} name is invalid")
    return value


def _human_deck_name(native_name: str) -> str:
    if "::" in native_name:
        raise RuntimeError("normalized Anki deck name is invalid")
    parts = native_name.split("\x1f")
    if any(not part or part != part.strip() for part in parts):
        raise RuntimeError("normalized Anki deck name is invalid")
    return "::".join(parts)


def _target_deck_ids(decks: dict[int, str], target: str) -> frozenset[int]:
    folded_target = target.casefold()
    child_prefix = f"{folded_target}::"
    return frozenset(
        identifier
        for identifier, name in decks.items()
        if name.casefold() == folded_target or name.casefold().startswith(child_prefix)
    )


def _card_matches_decks(
    row: tuple[object, ...],
    deck_ids: frozenset[int],
) -> bool:
    if len(row) != 16:
        raise RuntimeError("Anki collection card identity is invalid")
    card_id, deck_id, original_deck_id = row[0], row[2], row[13]
    if (
        not _is_positive_int(card_id)
        or not _is_positive_int(deck_id)
        or not _is_nonnegative_int(original_deck_id)
    ):
        raise RuntimeError("Anki collection card identity is invalid")
    return deck_id in deck_ids or (
        original_deck_id != 0 and original_deck_id in deck_ids
    )


def _validated_release_card_row(
    row: tuple[object, ...],
) -> tuple[int, int, int, int, int]:
    if (
        len(row) != 5
        or not _is_positive_int(row[0])
        or not _is_positive_int(row[1])
        or not _is_positive_int(row[2])
        or not _is_signed_int(row[3])
        or not _is_nonnegative_int(row[4])
    ):
        raise RuntimeError("release snapshot card row is invalid")
    return (int(row[0]), int(row[1]), int(row[2]), int(row[3]), int(row[4]))


def _release_card_matches_target(
    card: tuple[int, int, int, int, int],
    target_deck_ids: frozenset[int],
) -> bool:
    deck_id = card[2]
    original_deck_id = card[4]
    return deck_id in target_deck_ids or (
        original_deck_id != 0 and original_deck_id in target_deck_ids
    )


def _release_card_identity_matches_target(
    row: tuple[object, ...],
    target_deck_ids: frozenset[int],
) -> bool:
    if (
        len(row) != 3
        or not _is_positive_int(row[0])
        or not _is_positive_int(row[1])
        or not _is_nonnegative_int(row[2])
    ):
        raise RuntimeError("release snapshot cross-model card row is invalid")
    return row[1] in target_deck_ids or (
        row[2] != 0 and row[2] in target_deck_ids
    )


def _snapshot_file_identity(path: Path) -> tuple[tuple[int, int, int, int], str]:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise RuntimeError("release snapshot must remain a regular file")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    before_identity = (
        int(before.st_dev),
        int(before.st_ino),
        int(before.st_size),
        int(before.st_mtime_ns),
    )
    after_identity = (
        int(after.st_dev),
        int(after.st_ino),
        int(after.st_size),
        int(after.st_mtime_ns),
    )
    if before_identity != after_identity:
        raise RuntimeError("release snapshot changed while it was hashed")
    return before_identity, digest.hexdigest()


def _is_positive_int(value: object) -> TypeGuard[int]:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value <= MAX_ANKI_IDENTIFIER
    )


def _is_nonnegative_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_signed_int(value: object) -> TypeGuard[int]:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and -MAX_ANKI_IDENTIFIER <= value <= MAX_ANKI_IDENTIFIER
    )
