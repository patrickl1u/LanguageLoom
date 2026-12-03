"""Fresh sound-word preparation through the normal policy and Anki lookup boundary."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.content.dictionaries.sound_search import SoundWord
from anki_builder_app.interfaces.discord.workflows.selective_add.requests import (
    fetch_unsplit_examples_for_request,
    generate_unsplit_examples_for_request,
    save_reviewed_unsplit_for_request,
    prepare_selective_add_preview_for_request,
    prepare_sound_word_for_request,
)
from tests.helpers.selective_add_views import FakeContainer, _context
from tests.helpers.selective_workflows import FakeAnkiClientFactory, MultiReadingSenseLanguagePack, TERM, _workflow
from tests.helpers.language_packs import chinese_language_pack_with_entries, zhou_rows
from tests.helpers.selective_add_views import buttons_by_label
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.sound_search import (
    MandarinSoundIndex,
    MandarinSoundSearch,
)
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.interfaces.discord.workflows.selective_add.preparation import (
    send_selective_add_previews,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
)
from tests.fixtures.mandarin_sounds import DictionaryHttp


class NoFrequencies:
    def frequencies(self, terms):
        return FrequencyLookupResult({}, "offline")


class KaikkiPreviewJourneyTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_defined_zhou_opens_preview_without_sound_controls_even_with_legacy_conflict(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cedict.u8"
            path.write_text(
                "粥 粥 [zhou1] /congee/\n揍 揍 [zou4] /to hit/\n", encoding="utf-8"
            )
            sounds = MandarinSoundSearch(
                MandarinSoundIndex(CedictSource(path)),
                NoFrequencies(),
                DictionaryHttp().source(),
            )

            class Container(FakeContainer):
                def get(self, dependency):
                    return (
                        sounds
                        if dependency is MandarinSoundSearch
                        else super().get(dependency)
                    )

            for legacy in ((), ("粥␟␟character␟zhōu",)):
                with self.subTest(legacy=bool(legacy)):
                    clients = FakeAnkiClientFactory(existing_note_keys=legacy)
                    workflow = _workflow(
                        language_pack=chinese_language_pack_with_entries(zhou_rows()),
                        client_factory=clients,
                    )
                    container = Container(workflow=workflow)
                    messages = []

                    async def send(content=None, *, captured=messages, **kwargs):
                        captured.append({"content": content, **kwargs})

                    await send_selective_add_previews(
                        send,
                        container=container,
                        context=_context(),
                        raw_terms="粥",
                        max_terms=1,
                    )
                    view = messages[0]["view"]
                    self.assertIsInstance(view, SelectiveAddPreviewView)
                    self.assertFalse(view.add_unsplit.disabled)
                    self.assertEqual(view.add_unsplit.label, "Keep meanings together")
                    self.assertNotIn("Similar sounds", buttons_by_label(view))
                    self.assertIsNone(view.sound_suggestions)
                    self.assertFalse(
                        any(
                            call[0]
                            in {"add_notes", "update_note_fields", "delete_notes"}
                            for call in clients.client.calls
                        )
                    )


class SoundWordPreparationTests(unittest.TestCase):
    def test_whole_card_requests_reject_changed_profile_or_account_before_external_work(self):
        from anki_builder_app.deck_content.workflows.unsplit_examples import unsplit_example_targets

        clients = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=clients)
        container = FakeContainer(workflow=workflow)
        preview = prepare_selective_add_preview_for_request(container, _context(), TERM)
        target = unsplit_example_targets(preview)[0]
        clients.client.calls.clear()
        operations = (
            lambda context, original: fetch_unsplit_examples_for_request(container, context, original),
            lambda context, original: generate_unsplit_examples_for_request(container, context, original, target, ""),
            lambda context, original: save_reviewed_unsplit_for_request(container, context, original, {}, {}),
        )
        for operation in operations:
            for context, original in (
                (replace(_context(), profile_id="different-profile"), preview),
                (_context(), replace(preview, anki_account_binding="changed-account")),
                (_context(), replace(preview, language_pack_id="changed-language")),
            ):
                with self.assertRaises(PermissionError):
                    operation(context, original)
        self.assertEqual(clients.client.calls, [])

    def test_normal_preview_preserves_supported_guoyu_and_refreshes_its_targets(self):
        clients = FakeAnkiClientFactory()
        workflow = _workflow(
            language_pack=MultiReadingSenseLanguagePack(), client_factory=clients
        )
        container = FakeContainer(workflow=workflow)
        original = prepare_selective_add_preview_for_request(
            container, _context(), TERM
        )
        selection = prepare_sound_word_for_request(
            container,
            _context(),
            original,
            SoundWord(TERM, TERM, "pian2 yi2", ("cheap",)),
        )
        self.assertEqual(selection.bundle_pronunciation_map, {0: "piányí"})
        self.assertEqual(selection.selected_option_ids, ())
        self.assertTrue(selection.preview.card_state_snapshot.unsplit_cards)
        self.assertTrue(
            all(
                "piányí" in c.note_key
                for c in selection.preview.card_state_snapshot.unsplit_cards
                if c.is_target
            )
        )
        self.assertFalse(
            any(
                call[0]
                in {
                    "add_notes",
                    "update_note_fields",
                    "delete_notes",
                    "store_media_file",
                }
                for call in clients.client.calls
            )
        )

    def test_unattested_reading_not_forged_and_wrong_profile_rejected(self):
        workflow = _workflow(language_pack=MultiReadingSenseLanguagePack())
        container = FakeContainer(workflow=workflow)
        original = prepare_selective_add_preview_for_request(
            container, _context(), TERM
        )
        word = SoundWord(TERM, TERM, "zhou1", ("unmatched reading",))
        selection = prepare_sound_word_for_request(
            container, _context(), original, word
        )
        self.assertEqual(selection.bundle_pronunciation_map, {})
        self.assertEqual(selection.preview.bundles[0].pronunciation, "piányi")
        with self.assertRaises(PermissionError):
            prepare_sound_word_for_request(
                container,
                replace(_context(), profile_id="different-profile"),
                original,
                word,
            )
