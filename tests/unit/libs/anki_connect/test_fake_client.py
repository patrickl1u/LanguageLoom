"""Tests for the in-memory AnkiConnect fake client."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.libs.anki_connect.fake_client import FakeAnkiConnectClient


class FakeAnkiConnectClientTests(unittest.TestCase):
    """Verify fake runtime-profile actions match the helper contract."""

    def test_list_profiles_reports_current_profile_and_names(self) -> None:
        client = FakeAnkiConnectClient(
            current_profile="User 1",
            profiles=("User 1", "AnkiBuilderUser-123"),
        )

        result = client.invoke("ankiBuilderListProfiles")

        self.assertEqual(
            result,
            {"current_profile": "User 1", "profiles": ["User 1", "AnkiBuilderUser-123"]},
        )

    def test_load_existing_profile_rejects_missing_profile(self) -> None:
        client = FakeAnkiConnectClient(profiles=("User 1",))

        with self.assertRaisesRegex(RuntimeError, "Anki profile not found: Missing"):
            client.invoke("ankiBuilderLoadExistingProfile", {"profileName": "Missing"})

    def test_load_user_profile_creates_missing_profile_for_internal_sync(self) -> None:
        client = FakeAnkiConnectClient(profiles=("User 1",))

        result = client.invoke("ankiBuilderLoadUserProfile", {"profileName": "AnkiBuilderUser-123"})

        self.assertEqual(result, {"profile": "AnkiBuilderUser-123"})
        self.assertEqual(client.current_profile, "AnkiBuilderUser-123")
        self.assertIn("AnkiBuilderUser-123", client.profiles)

    def test_unload_creates_and_loads_the_neutral_idle_profile(self) -> None:
        client = FakeAnkiConnectClient(
            current_profile="AnkiBuilderUser-123",
            profiles=("User 1", "AnkiBuilderUser-123"),
        )

        result = client.invoke(
            "ankiBuilderUnloadToIdle",
            {"profileName": "AnkiBuilderIdle"},
        )

        self.assertEqual(result, {"profile": "AnkiBuilderIdle"})
        self.assertEqual(client.current_profile, "AnkiBuilderIdle")
        self.assertIn("AnkiBuilderIdle", client.profiles)
        with self.assertRaisesRegex(RuntimeError, "profileName is required"):
            client.invoke("ankiBuilderUnloadToIdle")

    def test_invoke_implements_readiness_sync_and_bulk_action_defaults(self) -> None:
        client = FakeAnkiConnectClient()

        self.assertEqual(client.invoke("version"), 5)
        self.assertIn("Chinese", client.invoke("deckNames"))
        self.assertIn("Japanese JSON Vocab", client.invoke("modelNames"))
        self.assertIn("Expression", client.invoke("modelFieldNames"))
        self.assertEqual(
            client.invoke("getDeckStats", {"decks": ["Chinese", "Japanese"]}),
            {
                "1": {
                    "name": "Chinese",
                    "new_count": 1,
                    "learn_count": 2,
                    "review_count": 3,
                    "total_in_deck": 4,
                },
                "2": {
                    "name": "Japanese",
                    "new_count": 2,
                    "learn_count": 3,
                    "review_count": 4,
                    "total_in_deck": 5,
                },
            },
        )
        self.assertEqual(client.invoke("getDeckStats", {"decks": "invalid"}), {})
        self.assertIsNone(client.invoke("createDeck"))
        self.assertEqual(client.invoke("findNotes"), [])
        self.assertEqual(client.invoke("notesInfo"), [])
        self.assertEqual(client.invoke("canAddNotes", {"notes": [{}, {}]}), [True, True])
        self.assertEqual(client.invoke("canAddNotes", {"notes": "invalid"}), [])
        self.assertEqual(client.invoke("addNotes", {"notes": [{}, {}]}), [1, 2])
        self.assertEqual(client.invoke("addNotes", {"notes": "invalid"}), [])
        self.assertEqual(client.invoke("ankiBuilderExportSyncState")["syncUser"], "fake-user")
        self.assertEqual(
            client.invoke("ankiBuilderProfileSwitchStatus"),
            {
                "ready": True,
                "background_operations": 0,
                "media_syncing": False,
            },
        )
        for action in (
            "ankiBuilderResetRegistration",
            "unknownAction",
        ):
            with self.subTest(action=action):
                self.assertIsNone(client.invoke(action))

    def test_existing_and_blank_runtime_profiles_preserve_fake_state(self) -> None:
        client = FakeAnkiConnectClient(profiles=("User 1",))

        self.assertEqual(
            client.invoke("ankiBuilderLoadExistingProfile", {"profileName": "User 1"}),
            {"profile": "User 1"},
        )
        self.assertEqual(
            client.invoke("ankiBuilderLoadUserProfile", {"profileName": "  "}),
            {"profile": ""},
        )
        self.assertEqual(client.current_profile, "User 1")

    def test_facade_helpers_record_dry_run_mutations_and_media(self) -> None:
        client = FakeAnkiConnectClient(media_by_filename={"word.mp3": b"audio"})
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        image_path = Path(temporary.name) / "image.png"
        audio_path = Path(temporary.name) / "audio.mp3"
        image_path.write_bytes(b"image")
        audio_path.write_bytes(b"audio")
        asset = MediaAsset(filename="image.png", path=image_path)

        self.assertEqual(client.find_cards("is:new"), [])
        self.assertEqual(client.set_card_due_values({}), 0)
        self.assertEqual(client.set_card_due_values({10: 20}, batch_size=7), 1)
        client.ensure_ready("Chinese", "Model", ["Front", "Back"])
        client.store_media_file(asset)
        client.store_media_path(audio_path, "custom.mp3")
        self.assertEqual(client.retrieve_media_file("word.mp3"), b"audio")
        self.assertIsNone(client.retrieve_media_file("missing.mp3"))
        self.assertEqual(client.build_note_index("Chinese", "Model", "Key"), {})
        client.update_note_fields(101, {"Front": "updated"})
        self.assertEqual(client.fields_by_note[101], {"Front": "updated"})
        self.assertEqual(client.note_card_ids(101), [])
        self.assertEqual(
            client.notes_info([101])[0]["fields"],
            {"Front": {"value": "updated"}},
        )
        self.assertEqual(client.cards_info([201]), [])
        client.add_tags(101, ["source::test", "pos::noun"])
        client.remove_tags([101], ["source::test"])
        self.assertEqual(client.tags_by_note[101], ["pos::noun"])
        client.change_deck([201], "Chinese")
        self.assertEqual(client.can_add_notes([{"fields": {}}]), [True])
        self.assertEqual(client.add_notes([{"fields": {}}, {"fields": {}}]), [1, 2])
        client.sync_full()

        actions = [action for action, _params in client.calls]
        self.assertIn("ankiBuilderSetNewCardDueValues", actions)
        self.assertIn("ensureReady", actions)
        self.assertIn("storeMediaFile", actions)
        self.assertIn("updateNoteFields", actions)
        self.assertEqual(actions[-1], "sync")

    def test_fake_media_storage_is_idempotent_and_rejects_overwrite(self) -> None:
        client = FakeAnkiConnectClient()

        absent = client.store_media_data("audio.mp3", "YXVkaW8=")
        repeated = client.store_media_data("audio.mp3", "YXVkaW8=")

        self.assertTrue(absent.absent_at_preflight)
        self.assertFalse(repeated.absent_at_preflight)
        self.assertEqual(client.media_by_filename["audio.mp3"], b"audio")
        self.assertEqual(
            [action for action, _params in client.calls],
            ["storeMediaFile"],
        )

        with self.assertRaisesRegex(RuntimeError, "refusing to overwrite"):
            client.store_media_data("audio.mp3", "ZGlmZmVyZW50")
        self.assertEqual(client.media_by_filename["audio.mp3"], b"audio")

    def test_ensure_note_cards_is_identity_pinned_and_idempotent(self) -> None:
        client = FakeAnkiConnectClient(
            fields_by_note={101: {"Key": "note-key-1"}},
            model_by_note={101: "Chinese Model"},
        )

        first = client.ensure_note_cards(
            101,
            expected_model_name="Chinese Model",
            note_key_field="Key",
            expected_note_key="note-key-1",
        )
        repeated = client.ensure_note_cards(
            101,
            expected_model_name="Chinese Model",
            note_key_field="Key",
            expected_note_key="note-key-1",
        )

        self.assertEqual(first, [10_101])
        self.assertEqual(repeated, first)
        self.assertEqual(client.cards_by_note[101], [10_101])
        self.assertEqual(
            [action for action, _params in client.calls],
            ["ankiBuilderEnsureNoteCards", "ankiBuilderEnsureNoteCards"],
        )

    def test_ensure_note_cards_rejects_a_changed_or_incomplete_identity(self) -> None:
        cases = (
            ("Other Model", "Key", "note-key-1", "model changed"),
            ("Chinese Model", "Missing", "note-key-1", "key field is missing"),
            ("Chinese Model", "Key", "other-key", "identity changed"),
        )
        for model_name, key_field, note_key, expected in cases:
            with self.subTest(expected=expected):
                client = FakeAnkiConnectClient(
                    fields_by_note={101: {"Key": "note-key-1"}},
                    model_by_note={101: "Chinese Model"},
                )

                with self.assertRaisesRegex(RuntimeError, expected):
                    client.ensure_note_cards(
                        101,
                        expected_model_name=model_name,
                        note_key_field=key_field,
                        expected_note_key=note_key,
                    )

                self.assertEqual(client.cards_by_note, {})

    def test_ensure_note_cards_typed_helper_rejects_malformed_ids(self) -> None:
        client = FakeAnkiConnectClient()
        for card_ids in ([], [0], [True], [201, 201]):
            with self.subTest(card_ids=card_ids):
                client.invoke = lambda *_args, ids=card_ids, **_kwargs: {
                    "note_id": 101,
                    "card_ids": ids,
                }

                with self.assertRaisesRegex(RuntimeError, "card ids"):
                    client.ensure_note_cards(
                        101,
                        expected_model_name="Chinese Model",
                        note_key_field="Key",
                        expected_note_key="note-key-1",
                    )

    def test_add_notes_rejects_malformed_or_duplicate_ids(self) -> None:
        notes = [{"fields": {}}, {"fields": {}}]
        for note_ids in ([0, None], [-1, None], [True, None], [7, 7], [7]):
            with self.subTest(note_ids=note_ids):
                client = FakeAnkiConnectClient()
                client.invoke = lambda *_args, ids=note_ids, **_kwargs: ids

                with self.assertRaisesRegex(RuntimeError, "add-note ids"):
                    client.add_notes(notes)


if __name__ == "__main__":
    unittest.main()
