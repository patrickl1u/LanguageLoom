"""Tests for guarded legacy Anki operation-tag cleanup."""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.errors import (
    AdministrationConflictError,
    AdministrationNotFoundError,
)
from anki_builder_app.administration.legacy_tags import (
    LegacyTagCleanupApplyDisabledError,
    LegacyTagCleanupRequest,
    LegacyTagCleanupService,
)
from anki_builder_app.anki_runtime import AnkiProfileLoadMode
from anki_builder_app.deck_content.templates import (
    CHINESE_VOCAB_TEMPLATE_ID,
    CardTemplateRegistry,
    ChineseVocabTemplate,
)
from anki_builder_app.study_profiles.models import StudyProfile


class LegacyTagCleanupServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = _AnkiState()
        self.dependencies = {
            "identities": MagicMock(),
            "accounts": MagicMock(),
            "profiles": MagicMock(),
            "card_templates": CardTemplateRegistry(
                {CHINESE_VOCAB_TEMPLATE_ID: ChineseVocabTemplate()}
            ),
            "gateway": _Gateway(self.state),
            "audit": MagicMock(),
        }
        self.service = LegacyTagCleanupService(**self.dependencies)
        self.user = SimpleNamespace(id=4)
        self.account = SimpleNamespace(
            account_id="owner-account",
            app_user_id=4,
            anki_runtime_id="primary",
            anki_profile_name="User 1",
            registration_status="registered",
            required_sync_state=lambda: {"hostNum": 31, "syncKey": "private"},
        )
        self.profile = StudyProfile(
            profile_id="owned-chinese",
            display_name="Owned Chinese",
            anki_runtime_id="primary",
            deck_name="Chinese",
            model_name="Chinese JSON Vocab+++",
            owner_user_id=123456789012345678,
        )
        self.dependencies["identities"].user_for_identity.return_value = self.user
        self.dependencies["accounts"].account_for_user.return_value = self.account
        self.dependencies["profiles"].profile_by_id.return_value = self.profile
        self.dependencies["profiles"].selected_profile_for_user.return_value = self.profile

    def test_preflight_counts_tags_without_mutating_or_syncing(self) -> None:
        result = self.service.inspect(_request())

        self.assertEqual(result.notes_changed, 2)
        self.assertEqual(result.tags_removed, 2)
        self.assertFalse(result.applied)
        self.assertNotIn("removeTags", self.state.actions)
        self.assertNotIn("sync", self.state.actions)
        context = self.dependencies["gateway"].contexts[0]
        self.assertEqual(context.profile_load_mode, AnkiProfileLoadMode.EXISTING_ONLY)
        self.assertEqual(context.profile_sync_state["syncKey"], "private")

    def test_remove_is_disabled_before_resolution_or_gateway_access(self) -> None:
        with self.assertRaisesRegex(
            LegacyTagCleanupApplyDisabledError,
            "APPLY is disabled.*durably recover",
        ):
            self.service.remove(_request())

        self.dependencies["identities"].user_for_identity.assert_not_called()
        self.assertEqual(self.dependencies["gateway"].contexts, [])
        self.assertEqual(self.state.actions, [])
        self.dependencies["audit"].record.assert_not_called()

    def test_inspect_rejects_missing_identity_and_account(self) -> None:
        self.dependencies["identities"].user_for_identity.return_value = None
        with self.assertRaisesRegex(AdministrationNotFoundError, "not registered"):
            self.service.inspect(_request())

        self.dependencies["identities"].user_for_identity.return_value = self.user
        self.dependencies["accounts"].account_for_user.return_value = None
        with self.assertRaisesRegex(AdministrationNotFoundError, "account was not found"):
            self.service.inspect(_request())

    def test_inspect_rejects_account_ownership_and_profile_name_mismatches(self) -> None:
        self.account.app_user_id = 99
        with self.assertRaisesRegex(AdministrationConflictError, "ownership"):
            self.service.inspect(_request())

        self.account.app_user_id = self.user.id
        self.account.anki_profile_name = "Other Profile"
        with self.assertRaisesRegex(AdministrationConflictError, "profile name"):
            self.service.inspect(_request())

    def test_inspect_rejects_invalid_stored_sync_state(self) -> None:
        self.account.required_sync_state = MagicMock(
            side_effect=ValueError("invalid sync state")
        )

        with self.assertRaisesRegex(AdministrationConflictError, "sync state"):
            self.service.inspect(_request())

class _Gateway:
    def __init__(self, state: "_AnkiState") -> None:
        self.state = state
        self.contexts = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        yield _Client(self.state)


class _AnkiState:
    def __init__(self) -> None:
        self.actions: list[str] = []
        self.tags_by_note = {
            100: ["favorite", _legacy_operation_tag("a")],
            101: [_legacy_operation_tag("b"), "anki_builder", "anki_builder_op_keep-me"],
        }


class _Client:
    def __init__(self, state: _AnkiState) -> None:
        self.state = state

    def invoke(self, action, params=None, **_kwargs):
        self.state.actions.append(action)
        if action == "findNotes":
            return [
                note_id
                for note_id, tags in self.state.tags_by_note.items()
                if any(tag.startswith("anki_builder_op_") for tag in tags)
            ]
        if action == "notesInfo":
            return [
                {
                    "noteId": note_id,
                    "tags": list(self.state.tags_by_note.get(note_id, [])),
                    "fields": {"NoteKey": {"value": f"key-{note_id}"}},
                    "cards": [note_id + 1_000],
                }
                for note_id in (params or {}).get("notes", [])
            ]
        raise AssertionError(f"unexpected action: {action}")

    def cards_info(self, card_ids):
        return [
            {"cardId": card_id, "deckName": "Chinese"}
            for card_id in card_ids
        ]

def _request() -> LegacyTagCleanupRequest:
    discord_user_id = 123_456_789_012_345_678
    return LegacyTagCleanupRequest(
        discord_user_id=discord_user_id,
        expected_profile_name="User 1",
        expected_target_id="owned-chinese",
        expected_deck_name="Chinese",
        expected_notes_changed=2,
        expected_tags_removed=2,
        confirmation=f"REMOVE-LEGACY-OPERATION-TAGS-{discord_user_id}",
    )


def _legacy_operation_tag(digit: str) -> str:
    return "anki_builder_op_" + digit * 64


if __name__ == "__main__":
    unittest.main()
