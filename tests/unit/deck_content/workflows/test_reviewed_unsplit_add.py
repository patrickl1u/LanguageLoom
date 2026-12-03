"""Confirmed whole-card sentences reach Anki without changing card identity."""

import unittest
from dataclasses import fields

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.reviewed_unsplit_add import (
    ReviewedUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    custom_selective_example_candidate,
)
from anki_builder_app.deck_content.workflows.unsplit_examples import (
    unsplit_example_targets,
)
from tests.helpers.selective_workflows import (
    MISSING_TERM,
    TERM,
    FakeAnkiClientFactory,
    FakeAudioFacade,
    FakeDefinitionLookupProvider,
    MissingDefinitionLanguagePack,
    _definition_lookup_result,
    _ready_preview,
    _workflow,
)


def reviewed(workflow):
    return ReviewedUnsplitAddWorkflow(
        **{
            f.name: getattr(workflow.unsplit, f.name)
            for f in fields(ReviewedUnsplitAddWorkflow)
        }
    )


def chosen(preview):
    return {
        target.note_key: custom_selective_example_candidate(
            target.note_key, f"這是{preview.primary}的例句。"
        )
        for target in unsplit_example_targets(preview)
    }


class ReviewedUnsplitTests(unittest.TestCase):
    def test_chosen_sentence_keeps_definitions_identity_and_schedule(self):
        audio, clients = FakeAudioFacade(), FakeAnkiClientFactory()
        workflow = _workflow(audio_facade=audio, client_factory=clients)
        preview = _ready_preview(workflow.preview, TERM)
        choices = chosen(preview)
        saved = reviewed(workflow).save(
            preview,
            selected_examples=choices,
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )
        self.assertEqual(saved.added, len(choices))
        self.assertTrue(saved.candidates)
        for candidate in saved.candidates:
            self.assertIn(candidate.note_key, choices)
            self.assertIn(
                choices[candidate.note_key].text, candidate.fields["ExampleFrag"]
            )
        for target in unsplit_example_targets(preview):
            card = next(c for c in saved.candidates if c.note_key == target.note_key)
            for definition in target.definitions:
                self.assertIn(definition, card.fields["Definition"])
        self.assertTrue(any("例句" in call[0] for call in audio.sentence_calls))
        cards = dict(clients.client.card_ids_by_note)
        refreshed = _ready_preview(workflow.preview, TERM)
        updated = reviewed(workflow).save(
            refreshed,
            selected_examples=chosen(refreshed),
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )
        self.assertEqual(updated.added, 0)
        self.assertEqual(clients.client.card_ids_by_note, cards)

    def test_incomplete_or_wrong_identity_never_writes_or_generates_audio(self):
        for choices in (
            {},
            {"wrong": custom_selective_example_candidate("wrong", "bad")},
        ):
            audio, clients = FakeAudioFacade(), FakeAnkiClientFactory()
            workflow = _workflow(audio_facade=audio, client_factory=clients)
            preview = _ready_preview(workflow.preview, TERM)
            clients.client.calls.clear()
            with self.assertRaises(ValueError):
                reviewed(workflow).save(
                    preview,
                    selected_examples=choices,
                    bundle_pronunciations={},
                    user_id=123,
                    guild_id=456,
                )
            self.assertEqual(audio.sentence_calls, [])
            self.assertFalse(
                any(
                    c[0] in {"add_notes", "update_note_fields"}
                    for c in clients.client.calls
                )
            )

    def test_custom_and_looked_up_definitions_use_explicit_sentence(self):
        for custom in (False, True):
            workflow = _workflow(
                language_pack=MissingDefinitionLanguagePack(),
                definition_lookup_provider=FakeDefinitionLookupProvider(
                    _definition_lookup_result()
                ),
            )
            preview = workflow.preview.prepare_add_preview(MISSING_TERM)
            if custom:
                preview = workflow.preview.apply_custom_definition(
                    preview,
                    DefinitionOverride(
                        definition="Chosen meaning", part_of_speech="Noun"
                    ),
                    bundle_index=None,
                    bundle_pronunciations={},
                )
            else:
                preview = workflow.preview.lookup_definition(
                    preview, bundle_pronunciations={}
                )
            preview = workflow.preview.refresh_card_states(preview)
            choices = chosen(preview)
            result = reviewed(workflow).save(
                preview,
                selected_examples=choices,
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )
            self.assertEqual(result.added, 1)
            baseline = _workflow(
                language_pack=MissingDefinitionLanguagePack(),
                definition_lookup_provider=FakeDefinitionLookupProvider(
                    _definition_lookup_result()
                ),
            )
            operation = (
                baseline.split.upsert_definition_override
                if custom
                else baseline.split.upsert_definition_lookup
            )
            original = operation(
                preview, bundle_pronunciations={}, user_id=123, guild_id=456
            )
            unchanged = set(original.candidates[0].fields) - {
                "ExampleFrag",
                "ExampleSource",
                "ExampleFlag",
                "ExampleTranslation",
                "SentenceAudio",
            }
            self.assertEqual(
                {k: result.candidates[0].fields[k] for k in unchanged},
                {k: original.candidates[0].fields[k] for k in unchanged},
            )
            self.assertIn(
                next(iter(choices.values())).text,
                result.candidates[0].fields["ExampleFrag"],
            )
