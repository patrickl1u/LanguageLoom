"""Smoke tests for the refactored library packages."""

from __future__ import annotations

import importlib
import importlib.util
import unittest


class LibraryImportTests(unittest.TestCase):
    """Verify each library package exposes its public integration points."""

    def test_audio_library_exports_facade(self) -> None:
        import anki_builder_app.audio.facade as facade
        from anki_builder_app.audio.facade import AudioSynthesisFacade

        self.assertTrue(callable(AudioSynthesisFacade))
        self.assertFalse(hasattr(facade, "default_audio_facade"))
        self.assertFalse(hasattr(facade, "synthesize_word"))
        self.assertFalse(hasattr(facade, "synthesize_sentence"))
        self.assertFalse(hasattr(AudioSynthesisFacade, "warm_up"))

    def test_examples_library_exports_current_provider_contract(self) -> None:
        import anki_builder_app.content.examples as examples
        from anki_builder_app.content.examples import (
            ExampleProvider,
            TatoebaExampleProvider,
        )

        self.assertTrue(callable(ExampleProvider))
        self.assertTrue(callable(TatoebaExampleProvider))
        self.assertFalse(hasattr(examples, "CorpusExampleProvider"))
        self.assertFalse(hasattr(examples, "ExampleLookupChain"))
        self.assertFalse(hasattr(examples, "create_default_example_chain"))

    def test_corpora_library_exports_indexed_searcher(self) -> None:
        from anki_builder_app.content.corpora.index import IndexedCorpusSearcher

        self.assertTrue(callable(IndexedCorpusSearcher))

    def test_builder_module_is_removed(self) -> None:
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("anki_builder_app.builder")

    def test_composition_is_canonical_bootstrap_package(self) -> None:
        from anki_builder_app.composition import (
            DiscordRequestContext,
            create_app_container,
        )

        self.assertTrue(callable(DiscordRequestContext))
        self.assertTrue(callable(create_app_container))
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module(".".join(("anki_builder_app", "di")))

    def test_dictionary_and_card_owners_import_directly(self) -> None:
        from anki_builder_app.deck_content.bundles import (
            build_bundles,
            render_definitions,
        )
        from anki_builder_app.deck_content.schema import build_note_key
        from anki_builder_app.content.dictionaries.chinese import resolve_entries

        self.assertTrue(callable(build_bundles))
        self.assertTrue(callable(build_note_key))
        self.assertTrue(callable(render_definitions))
        self.assertTrue(callable(resolve_entries))

    def test_deck_content_workflows_export_card_operations(self) -> None:
        from anki_builder_app.deck_content.workflows.add_card_candidates import (
            build_candidates_for_term,
        )
        from anki_builder_app.deck_content.workflows.add_cards import (
            upsert_candidates,
        )
        from anki_builder_app.deck_content.workflows.note_lookup import (
            find_notes_by_lookup_term,
        )
        from anki_builder_app.deck_content.workflows.rebuild import rebuild_note_fields

        self.assertTrue(callable(build_candidates_for_term))
        self.assertTrue(callable(upsert_candidates))
        self.assertTrue(callable(find_notes_by_lookup_term))
        self.assertTrue(callable(rebuild_note_fields))

    def test_discord_library_exports_workflows(self) -> None:
        if importlib.util.find_spec("discord") is None:
            self.skipTest("discord package is not installed")

        from anki_builder_app.interfaces.discord.commands import register_commands
        from anki_builder_app.interfaces.discord.workflows.edit_cards import (
            EditCardView,
        )
        from anki_builder_app.interfaces.discord.workflows.rebuild_cards import (
            RebuildConfirmView,
        )
        from anki_builder_app.interfaces.discord.workflows.edit_note_selection import (
            NoteSelectView,
        )
        self.assertTrue(callable(register_commands))
        self.assertTrue(callable(EditCardView))
        self.assertTrue(callable(NoteSelectView))
        self.assertTrue(callable(RebuildConfirmView))

    def test_merged_bot_libraries_export_message_handlers(self) -> None:
        if importlib.util.find_spec("discord") is None:
            self.skipTest("discord package is not installed")

        from anki_builder_app.interfaces.discord.messages import (
            AutoAddCardsMessageHandler,
            TranslateMessageHandler,
        )
        from anki_builder_app.content.translation import TranslationWorkflow

        self.assertTrue(callable(AutoAddCardsMessageHandler))
        self.assertTrue(callable(TranslateMessageHandler))
        self.assertTrue(callable(TranslationWorkflow))

    def test_anki_library_exports_fake_client(self) -> None:
        from anki_builder_app.libs.anki_connect import (
            AnkiClientFactory,
            FakeAnkiConnectClient,
        )

        client = FakeAnkiConnectClient()

        self.assertEqual(client.invoke("version"), 5)
        self.assertTrue(callable(AnkiClientFactory))


if __name__ == "__main__":
    unittest.main()
