"""Tests for session-aware add-card candidate preparation."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.deck_content.models import AltFormPatch, GeneratedNoteCandidate
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.add_card_preparation import (
    _build_missing_canonical_candidates,
    best_canonical_build_target,
    prepare_candidate_results,
)
from anki_builder_app.languages import DictionaryLookupResult, DictionarySeed


class AddCardPreparationTests(unittest.TestCase):
    """Verify slow generation happens after preflight sessions close."""

    def test_best_build_target_prefers_dictionary_evidence(self) -> None:
        language_pack = Mock()
        language_pack.secondary_form.side_effect = lambda term: f"secondary:{term}"
        language_pack.dictionary_seed.side_effect = [
            DictionarySeed(definitions=(), pronunciation=""),
            DictionarySeed(definitions=("definition",), pronunciation=""),
        ]

        target = best_canonical_build_target(
            AltFormPatch(
                term="variant",
                canonical_candidates=("first", "supported"),
            ),
            language_pack,
        )

        self.assertEqual(target, "supported")

    def test_build_missing_canonical_adds_variant_to_generated_candidate(self) -> None:
        language_pack = Mock()
        language_pack.secondary_form.return_value = "secondary"
        language_pack.dictionary_seed.return_value = DictionarySeed(
            definitions=("definition",),
            pronunciation="",
        )
        lookup = DictionaryLookupResult(requested_term="canonical")
        language_pack.dictionary_lookup.return_value = lookup
        generated = _candidate()

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_preparation."
            "build_candidates_for_term",
            return_value=[generated],
        ) as build_candidates:
            result = _build_missing_canonical_candidates(
                AltFormPatch(
                    term="a&b",
                    canonical_candidates=("canonical",),
                ),
                {"canonical": "image.jpg"},
                123,
                456,
                language_pack=language_pack,
                card_template=ChineseVocabTemplate(),
                audio_facade=Mock(),
                example_provider=Mock(),
                sense_fallback_provider=Mock(),
                media_dir=Path("media"),
            )

        self.assertEqual(result, [generated])
        self.assertEqual(generated.fields["AltForms"], "a&amp;b")
        self.assertEqual(
            build_candidates.call_args.args[:5],
            ("canonical", lookup, {"canonical": "image.jpg"}, 123, 456),
        )

    def test_missing_canonical_generation_runs_after_preflight_session_closes(
        self,
    ) -> None:
        sessions = _RecordingRepositorySessions()
        generated = _candidate()
        patch_candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )

        with (
            patch(
                "anki_builder_app.deck_content.workflows.add_card_preparation."
                "find_canonical_notes",
                return_value=(None, []),
            ),
            patch(
                "anki_builder_app.deck_content.workflows.add_card_preparation."
                "_build_missing_canonical_candidates",
                return_value=[generated],
            ) as build_missing,
        ):
            result = prepare_candidate_results(
                [patch_candidate],
                user_id=123,
                guild_id=None,
                repository_sessions=sessions,
                language_pack=Mock(),
                card_template=ChineseVocabTemplate(),
                audio_facade=Mock(),
                image_repository=Mock(load=Mock(return_value={})),
                example_provider=Mock(),
                sense_fallback_provider=Mock(),
                media_dir=Path("media"),
            )

        self.assertEqual(result, [generated])
        self.assertFalse(sessions.active)
        self.assertFalse(build_missing.call_args.kwargs["audio_facade"] is None)
        self.assertEqual(sessions.events, ["open", "close"])

    def test_existing_canonical_remains_a_patch_for_final_persistence(self) -> None:
        sessions = _RecordingRepositorySessions()
        patch_candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_preparation."
            "find_canonical_notes",
            return_value=("canonical", [Mock()]),
        ):
            result = prepare_candidate_results(
                [patch_candidate],
                user_id=123,
                guild_id=None,
                repository_sessions=sessions,
                language_pack=Mock(),
                card_template=ChineseVocabTemplate(),
                audio_facade=Mock(),
                image_repository=Mock(),
                example_provider=Mock(),
                sense_fallback_provider=Mock(),
                media_dir=Path("media"),
            )

        self.assertEqual(result, [patch_candidate])
        self.assertEqual(sessions.events, ["open", "close"])

    def test_preparation_preserves_generated_and_existing_patch_order(self) -> None:
        sessions = _RecordingRepositorySessions()
        first = _candidate()
        patch_candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )
        last = _candidate(note_key="last-key")

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_preparation."
            "find_canonical_notes",
            return_value=("canonical", [Mock()]),
        ):
            result = prepare_candidate_results(
                [first, patch_candidate, last],
                user_id=123,
                guild_id=None,
                repository_sessions=sessions,
                language_pack=Mock(),
                card_template=ChineseVocabTemplate(),
                audio_facade=Mock(),
                image_repository=Mock(),
                example_provider=Mock(),
                sense_fallback_provider=Mock(),
                media_dir=Path("media"),
            )

        self.assertEqual(result, [first, patch_candidate, last])


class _RecordingRepositorySessions:
    def __init__(self) -> None:
        self.repository = Mock()
        self.active = False
        self.events: list[str] = []

    @contextmanager
    def open(self):
        self.active = True
        self.events.append("open")
        try:
            yield self.repository
        finally:
            self.active = False
            self.events.append("close")


def _candidate(*, note_key: str = "note-key") -> GeneratedNoteCandidate:
    return GeneratedNoteCandidate(
        term="canonical",
        note_key=note_key,
        fields={
            "NoteKey": note_key,
            "Traditional": "canonical",
            "AltForms": "",
        },
        tags=["anki_builder"],
        media=[],
        display_label="canonical",
        detail_label="Verb",
    )


if __name__ == "__main__":
    unittest.main()
