from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import re
from typing import Any, cast
import unittest
from unittest.mock import patch

from anki_builder_app.administration import study_target_clone_data as clone_data
from anki_builder_app.administration.study_target_clone_data import (
    MediaReference,
    build_clone_snapshot,
    build_media_name_map,
    extract_local_media_references,
    map_clone_deck_name,
    media_prefix_for_target,
    prepare_clone,
    remove_legacy_operation_tags,
    rewrite_media_references,
    stable_content_fingerprint,
)

_LEGACY_TAG = "anki_builder_op_" + "a" * 64


class StudyTargetCloneDataTests(unittest.TestCase):
    def test_build_snapshot_normalizes_exact_note_and_card_inventory(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(102, 202, note_key="second"), _note_row(101, 201)],
            [
                _card_row(202, 102, deck="Chinese::HSK"),
                _card_row(201, 101),
            ],
            source_deck_root="Chinese",
        )

        self.assertEqual(snapshot.model_name, "Chinese JSON Vocab+++")
        self.assertEqual([note.source_note_id for note in snapshot.notes], [101, 102])
        self.assertEqual(snapshot.notes[0].note_key, "first")
        self.assertEqual(snapshot.notes[1].source_deck_name, "Chinese::HSK")
        self.assertEqual(
            snapshot.notes[0].tags,
            ("anki_builder", _LEGACY_TAG, "anki_builder_op_keep-me"),
        )
        self.assertEqual(
            snapshot.media_filenames,
            ("picture one.png", "sentence.mp3", "word.mp3"),
        )
        self.assertRegex(snapshot.content_fingerprint, r"^[0-9a-f]{64}$")
        self.assertEqual(
            stable_content_fingerprint(snapshot), snapshot.content_fingerprint
        )

    def test_snapshot_fingerprint_is_stable_across_input_and_mapping_order(self) -> None:
        notes = [_note_row(101, 201), _note_row(102, 202, note_key="second")]
        cards = [_card_row(201, 101), _card_row(202, 102, deck="Chinese::HSK")]
        reversed_notes = [
            _note_row(102, 202, note_key="second", reverse_fields=True),
            _note_row(101, 201, reverse_fields=True),
        ]
        for row in reversed_notes:
            row["tags"] = list(reversed(row["tags"]))

        first = build_clone_snapshot(
            notes, cards, source_deck_root="Chinese"
        )
        second = build_clone_snapshot(
            reversed_notes,
            list(reversed(cards)),
            source_deck_root="Chinese",
        )

        self.assertEqual(first.content_fingerprint, second.content_fingerprint)

    def test_snapshot_fingerprint_changes_when_source_content_changes(self) -> None:
        original = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )
        changed_row = _note_row(101, 201)
        changed_row["fields"]["Traditional"]["value"] = "changed"
        changed = build_clone_snapshot(
            [changed_row],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )

        self.assertNotEqual(original.content_fingerprint, changed.content_fingerprint)

    def test_snapshot_rejects_partial_or_extra_card_inventory(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing for source card 201"):
            build_clone_snapshot(
                [_note_row(101, 201)], [], source_deck_root="Chinese"
            )

        with self.assertRaisesRegex(ValueError, "outside the exact notesInfo snapshot"):
            build_clone_snapshot(
                [_note_row(101, 201)],
                [_card_row(201, 101), _card_row(202, 102)],
                source_deck_root="Chinese",
            )

    def test_snapshot_requires_card_note_and_model_ownership(self) -> None:
        missing_note = _card_row(201, 101)
        del missing_note["note"]
        with self.assertRaisesRegex(ValueError, "missing its note id"):
            build_clone_snapshot(
                [_note_row(101, 201)],
                [missing_note],
                source_deck_root="Chinese",
            )

        missing_model = _card_row(201, 101)
        del missing_model["modelName"]
        with self.assertRaisesRegex(ValueError, "modelName"):
            build_clone_snapshot(
                [_note_row(101, 201)],
                [missing_model],
                source_deck_root="Chinese",
            )

    def test_snapshot_rejects_card_outside_source_root(self) -> None:
        with self.assertRaisesRegex(ValueError, "outside root"):
            build_clone_snapshot(
                [_note_row(101, 201)],
                [_card_row(201, 101, deck="Chinese2")],
                source_deck_root="Chinese",
            )

    def test_snapshot_rejects_one_note_spanning_exact_decks(self) -> None:
        row = _note_row(101, 201)
        row["cards"] = [201, 202]

        with self.assertRaisesRegex(ValueError, "multiple exact decks"):
            build_clone_snapshot(
                [row],
                [
                    _card_row(201, 101),
                    _card_row(202, 101, deck="Chinese::HSK"),
                ],
                source_deck_root="Chinese",
            )

    def test_snapshot_rejects_duplicate_note_keys_and_mixed_models(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate semantic note key"):
            build_clone_snapshot(
                [_note_row(101, 201), _note_row(102, 202)],
                [_card_row(201, 101), _card_row(202, 102)],
                source_deck_root="Chinese",
            )

        other_model = _note_row(102, 202, note_key="second")
        other_model["modelName"] = "Other"
        with self.assertRaisesRegex(ValueError, "multiple note models"):
            build_clone_snapshot(
                [_note_row(101, 201), other_model],
                [
                    _card_row(201, 101),
                    _card_row(202, 102, model="Other"),
                ],
                source_deck_root="Chinese",
            )

    def test_map_clone_deck_name_preserves_relative_subdeck(self) -> None:
        self.assertEqual(
            map_clone_deck_name(
                "Chinese",
                source_deck_root="Chinese",
                destination_deck_root="AnkiBuilder Canary::Chinese",
            ),
            "AnkiBuilder Canary::Chinese",
        )
        self.assertEqual(
            map_clone_deck_name(
                "Chinese::Discord::New",
                source_deck_root="Chinese",
                destination_deck_root="AnkiBuilder Canary::Chinese",
            ),
            "AnkiBuilder Canary::Chinese::Discord::New",
        )
        with self.assertRaisesRegex(ValueError, "outside root"):
            map_clone_deck_name(
                "Chinese2::Discord",
                source_deck_root="Chinese",
                destination_deck_root="Canary",
            )

    def test_extract_local_media_references_ignores_urls_and_paths(self) -> None:
        references = extract_local_media_references(
            {
                "Audio": (
                    "[sound:word.mp3] [sound:https://example.test/remote.mp3] "
                    "[sound:../outside.mp3]"
                ),
                "Picture": (
                    '<img src="picture&amp;one.png">'
                    "<audio src='sentence.mp3'></audio>"
                    '<img src="https://example.test/remote.png">'
                    '<img src="/absolute.png">'
                    '<img data-src="lazy.png">'
                ),
            }
        )

        self.assertEqual(
            references,
            (
                MediaReference("Audio", "sound", "word.mp3"),
                MediaReference("Picture", "html_src", "picture&one.png"),
                MediaReference("Picture", "html_src", "sentence.mp3"),
            ),
        )

    def test_media_discovery_rejects_unimplemented_embedding_syntax(self) -> None:
        for value in (
            '<img srcset="one.png 1x, two.png 2x">',
            '<video poster="poster.png"></video>',
            '<div style="background: url(image.png)"></div>',
            '<script>const value = \'src="word.mp3"\';</script>',
        ):
            with self.subTest(value=value), self.assertRaisesRegex(
                ValueError,
                "unsupported embedded-media syntax",
            ):
                extract_local_media_references({"Media": value})

    def test_rewrite_media_references_only_rewrites_mapped_local_values(self) -> None:
        value = (
            "[sound:word.mp3] [sound:https://example.test/word.mp3] "
            '<img src="picture&amp;one.png"> '
            "<audio SRC='sentence.mp3'></audio> "
            '<img src="https://example.test/picture&amp;one.png"> '
            '<img data-src="word.mp3">'
        )

        rewritten = rewrite_media_references(
            value,
            {
                "word.mp3": "clone_word.mp3",
                "picture&one.png": "clone_picture.png",
                "sentence.mp3": "clone_sentence.mp3",
            },
        )

        self.assertIn("[sound:clone_word.mp3]", rewritten)
        self.assertIn("[sound:https://example.test/word.mp3]", rewritten)
        self.assertIn('src="clone_picture.png"', rewritten)
        self.assertIn("SRC='clone_sentence.mp3'", rewritten)
        self.assertIn('src="https://example.test/picture&amp;one.png"', rewritten)
        self.assertIn('data-src="word.mp3"', rewritten)

    def test_media_mapping_is_stable_target_specific_and_safe(self) -> None:
        first = build_media_name_map(
            ["sentence voice.mp3", "image.png", "image.png"],
            destination_target_id="canary/205:Chinese",
        )
        second = build_media_name_map(
            ["image.png", "sentence voice.mp3"],
            destination_target_id="canary/205:Chinese",
        )
        other = build_media_name_map(
            ["image.png", "sentence voice.mp3"],
            destination_target_id="other-target",
        )

        self.assertEqual(first, second)
        self.assertNotEqual(
            [item.destination_filename for item in first],
            [item.destination_filename for item in other],
        )
        prefix = media_prefix_for_target("canary/205:Chinese")
        self.assertTrue(all(item.destination_filename.startswith(prefix) for item in first))
        self.assertTrue(
            all(
                re.fullmatch(r"[A-Za-z0-9_.-]+", item.destination_filename)
                for item in first
            )
        )
        bounded = build_media_name_map(
            [("x" * 116) + ".mp3"],
            destination_target_id="target-" + ("z" * 200),
        )
        self.assertLessEqual(
            len(bounded[0].destination_filename.encode("utf-8")),
            120,
        )

    def test_media_mapping_rejects_casefold_source_collision(self) -> None:
        with self.assertRaisesRegex(ValueError, "case-insensitively"):
            build_media_name_map(
                ["Audio.MP3", "audio.mp3"],
                destination_target_id="target",
            )

    def test_remove_legacy_tags_removes_only_exact_lowercase_digest(self) -> None:
        tags = remove_legacy_operation_tags(
            [
                _LEGACY_TAG,
                "anki_builder",
                "anki_builder_op_keep-me",
                "anki_builder_op_" + "A" * 64,
                "anki_builder_op_" + "b" * 63,
                f" {_LEGACY_TAG}",
            ]
        )

        self.assertNotIn(_LEGACY_TAG, tags)
        self.assertIn("anki_builder_op_keep-me", tags)
        self.assertIn("anki_builder_op_" + "A" * 64, tags)
        self.assertIn("anki_builder_op_" + "b" * 63, tags)
        self.assertIn(f" {_LEGACY_TAG}", tags)

    def test_prepare_clone_retains_note_key_and_builds_fresh_add_note_payload(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101, deck="Chinese::Discord")],
            source_deck_root="Chinese",
        )

        prepared = prepare_clone(
            snapshot,
            destination_target_id="canary-205-chinese",
            destination_deck_root="AnkiBuilder Canary::Chinese",
        )
        note = prepared.notes[0]
        payload = note.add_note_payload()
        payload_fields = cast(dict[str, str], payload["fields"])
        media_map = {
            item.source_filename: item.destination_filename
            for item in prepared.media_name_map
        }

        self.assertEqual(note.note_key, "first")
        self.assertEqual(dict(note.fields)["NoteKey"], "first")
        self.assertEqual(
            note.destination_deck_name,
            "AnkiBuilder Canary::Chinese::Discord",
        )
        self.assertNotIn(_LEGACY_TAG, note.tags)
        self.assertIn("anki_builder_op_keep-me", note.tags)
        self.assertEqual(payload["options"], {"allowDuplicate": True})
        self.assertNotIn("noteId", payload)
        self.assertNotIn("cards", payload)
        self.assertEqual(payload_fields["NoteKey"], "first")
        self.assertIn(media_map["word.mp3"], payload_fields["Audio"])
        self.assertEqual(
            stable_content_fingerprint(prepared), prepared.content_fingerprint
        )

    def test_prepare_clone_validates_the_media_map_once_for_the_whole_plan(self) -> None:
        note_rows = [
            _note_row(index, index + 10_000, note_key=f"key-{index}")
            for index in range(1, 51)
        ]
        card_rows = [
            _card_row(index + 10_000, index)
            for index in range(1, 51)
        ]
        snapshot = build_clone_snapshot(
            note_rows,
            card_rows,
            source_deck_root="Chinese",
        )

        with patch.object(
            clone_data,
            "_validated_media_mapping",
            wraps=clone_data._validated_media_mapping,
        ) as validate:
            prepare_clone(
                snapshot,
                destination_target_id="canary-205-chinese",
                destination_deck_root="AnkiBuilder Canary::Chinese",
            )

        self.assertEqual(validate.call_count, 1)

    def test_prepared_fingerprint_changes_with_destination(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )

        first = prepare_clone(
            snapshot,
            destination_target_id="target-a",
            destination_deck_root="Canary A",
        )
        second = prepare_clone(
            snapshot,
            destination_target_id="target-b",
            destination_deck_root="Canary B",
        )

        self.assertNotEqual(first.content_fingerprint, second.content_fingerprint)

    def test_prepare_rejects_tampered_snapshot_and_source_deck_destination(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )
        with self.assertRaisesRegex(ValueError, "fingerprint does not match"):
            prepare_clone(
                replace(snapshot, content_fingerprint="0" * 64),
                destination_target_id="target",
                destination_deck_root="Canary",
            )
        with self.assertRaisesRegex(ValueError, "must differ"):
            prepare_clone(
                snapshot,
                destination_target_id="target",
                destination_deck_root="Chinese",
            )

    def test_snapshot_dataclasses_are_immutable(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )

        with self.assertRaises(FrozenInstanceError):
            snapshot.source_deck_root = "Other"  # type: ignore[misc]

    def test_validation_rejects_invalid_media_mapping_and_malformed_fields(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid local Anki media"):
            build_media_name_map(
                ["../outside.mp3"], destination_target_id="target"
            )
        with self.assertRaisesRegex(ValueError, "duplicate destination"):
            rewrite_media_references(
                "[sound:a.mp3]",
                {"a.mp3": "same.mp3", "b.mp3": "same.mp3"},
            )
        with self.assertRaisesRegex(ValueError, "case-insensitive collision"):
            rewrite_media_references(
                "[sound:a.mp3]",
                {"a.mp3": "Same.mp3", "b.mp3": "same.mp3"},
            )
        malformed = _note_row(101, 201)
        malformed["fields"]["NoteKey"] = "not-a-notesInfo-field"
        with self.assertRaisesRegex(ValueError, "must be a mapping"):
            build_clone_snapshot(
                [malformed],
                [_card_row(201, 101)],
                source_deck_root="Chinese",
            )

    def test_snapshot_and_prepared_helpers_return_detached_payloads(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )
        fields = snapshot.notes[0].fields_dict()
        fields["NoteKey"] = "changed"
        self.assertEqual(snapshot.notes[0].note_key, "first")

        prepared = prepare_clone(
            snapshot,
            destination_target_id="target",
            destination_deck_root="Canary",
        )
        payloads = prepared.add_note_payloads()
        cast(dict[str, str], payloads[0]["fields"])["NoteKey"] = "changed"
        self.assertEqual(dict(prepared.notes[0].fields)["NoteKey"], "first")

    def test_snapshot_rejects_duplicate_and_incomplete_note_inventory(self) -> None:
        cases: tuple[tuple[str, list[dict[str, Any]], list[dict[str, Any]]], ...] = (
            (
                "duplicate notesInfo noteId",
                [_note_row(101, 201), _note_row(101, 202, note_key="second")],
                [_card_row(201, 101), _card_row(202, 101)],
            ),
            (
                "missing 'NoteKey'",
                [
                    {
                        **_note_row(101, 201),
                        "fields": {
                            "Traditional": {"value": "word", "order": 0},
                        },
                    }
                ],
                [_card_row(201, 101)],
            ),
            (
                "has no cards",
                [{**_note_row(101, 201), "cards": []}],
                [],
            ),
            (
                "belongs to multiple notes",
                [_note_row(101, 201), _note_row(102, 201, note_key="second")],
                [_card_row(201, 101)],
            ),
            (
                "points to note 102, not 101",
                [_note_row(101, 201)],
                [_card_row(201, 102)],
            ),
            (
                "model does not match note 101",
                [_note_row(101, 201)],
                [_card_row(201, 101, model="Other")],
            ),
            ("at least one note", [], [],),
        )
        for message, notes, cards in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                ValueError,
                message,
            ):
                build_clone_snapshot(notes, cards, source_deck_root="Chinese")

    def test_snapshot_rejects_malformed_card_and_field_shapes(self) -> None:
        duplicate_card = _card_row(201, 101)
        conflicting_card = {**_card_row(201, 101), "noteId": 102}
        bad_name = _note_row(101, 201)
        bad_name["fields"] = {"": {"value": "bad"}}
        bad_value = _note_row(101, 201)
        bad_value["fields"] = {"NoteKey": {"value": 1}}
        empty_fields = _note_row(101, 201)
        empty_fields["fields"] = {}
        cases = (
            ("duplicate cardsInfo cardId", [_note_row(101, 201)], [duplicate_card, duplicate_card]),
            ("conflicting note ids", [_note_row(101, 201)], [conflicting_card]),
            ("field names must be", [bad_name], [_card_row(201, 101)]),
            ("must contain a string value", [bad_value], [_card_row(201, 101)]),
            ("fields must not be empty", [empty_fields], [_card_row(201, 101)]),
        )
        for message, notes, cards in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                ValueError,
                message,
            ):
                build_clone_snapshot(notes, cards, source_deck_root="Chinese")

    def test_media_and_scalar_validation_rejects_unsafe_values(self) -> None:
        media_mapping_cases = (
            ({"../source.mp3": "dest.mp3"}, "invalid source"),
            ({"source.mp3": "../dest.mp3"}, "invalid destination"),
            ({"source[1].mp3": "dest.mp3"}, "invalid source"),
            ({"source\x01.mp3": "dest.mp3"}, "invalid source"),
        )
        for mapping, message in media_mapping_cases:
            with self.subTest(mapping=mapping), self.assertRaisesRegex(
                ValueError,
                message,
            ):
                rewrite_media_references("[sound:source.mp3]", mapping)

        with self.assertRaisesRegex(ValueError, "empty deck component"):
            map_clone_deck_name(
                "Chinese:: ",
                source_deck_root="Chinese",
                destination_deck_root="Canary",
            )
        with self.assertRaisesRegex(ValueError, "positive integer"):
            build_clone_snapshot(
                [{**_note_row(101, 201), "noteId": True}],
                [_card_row(201, 101)],
                source_deck_root="Chinese",
            )

    def test_bare_and_self_closing_media_and_fingerprint_type_guards(self) -> None:
        references = extract_local_media_references(
            {"Media": '<img src="self-closing.png" />'}
        )
        self.assertEqual(
            references,
            (MediaReference("Media", "html_src", "self-closing.png"),),
        )
        self.assertEqual(
            rewrite_media_references(
                "<img src=picture.png>",
                {"picture.png": "clone.png"},
            ),
            "<img src=clone.png>",
        )
        with self.assertRaisesRegex(TypeError, "unsupported clone fingerprint"):
            stable_content_fingerprint(cast(Any, object()))

    def test_prepare_rejects_semantic_key_changed_inside_snapshot(self) -> None:
        snapshot = build_clone_snapshot(
            [_note_row(101, 201)],
            [_card_row(201, 101)],
            source_deck_root="Chinese",
        )
        tampered_note = replace(snapshot.notes[0], note_key="other")
        tampered = replace(snapshot, notes=(tampered_note,))
        tampered = replace(
            tampered,
            content_fingerprint=stable_content_fingerprint(tampered),
        )

        with self.assertRaisesRegex(ValueError, "changed the semantic NoteKey"):
            prepare_clone(
                tampered,
                destination_target_id="target",
                destination_deck_root="Canary",
            )


def _note_row(
    note_id: int,
    card_id: int,
    *,
    note_key: str = "first",
    reverse_fields: bool = False,
) -> dict[str, Any]:
    fields = {
        "NoteKey": {"value": note_key, "order": 0},
        "Traditional": {"value": "word", "order": 1},
        "Audio": {
            "value": "[sound:word.mp3] [sound:https://example.test/remote.mp3]",
            "order": 2,
        },
        "Media": {
            "value": (
                '<img src="picture one.png">'
                "<audio src='sentence.mp3'></audio>"
                '<img src="https://example.test/remote.png">'
            ),
            "order": 3,
        },
    }
    if reverse_fields:
        fields = dict(reversed(list(fields.items())))
    return {
        "noteId": note_id,
        "modelName": "Chinese JSON Vocab+++",
        "tags": ["anki_builder_op_keep-me", _LEGACY_TAG, "anki_builder"],
        "fields": fields,
        "cards": [card_id],
    }


def _card_row(
    card_id: int,
    note_id: int,
    *,
    deck: str = "Chinese",
    model: str = "Chinese JSON Vocab+++",
) -> dict[str, object]:
    return {
        "cardId": card_id,
        "note": note_id,
        "deckName": deck,
        "modelName": model,
    }


if __name__ == "__main__":
    unittest.main()
