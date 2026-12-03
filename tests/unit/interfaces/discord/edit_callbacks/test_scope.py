"""Tests for narrow request-scoped Discord edit callback gateways."""

from __future__ import annotations
from anki_builder_app.audio.editing import AudioEditContext

from unittest.mock import Mock
import unittest

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.deck_content.mutation_results import MutationIdentity
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.interfaces.discord.edit_callbacks.definition import (
    EditDefinitionGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_mutation import (
    EditNoteMutationGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.selective_sense import (
    SelectiveSenseCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.word_audio import (
    EditWordAudioGateway,
)


class DiscordEditCallbackGatewayTests(unittest.TestCase):
    """Verify each callback operation opens a fresh request scope."""

    def setUp(self) -> None:
        self.word_audio = Mock()
        self.definitions = Mock()
        self.mutations = Mock()
        self.preview_workflow = Mock()
        self.example_workflow = Mock()
        self.split_workflow = Mock()
        self.container = RecordingContainer(
            {
                EditWordAudioService: self.word_audio,
                EditDefinitionService: self.definitions,
                EditNoteMutationService: self.mutations,
                SelectiveSensePreviewWorkflow: self.preview_workflow,
                SelectiveSenseExampleWorkflow: self.example_workflow,
                ManualExampleLookup: self.example_workflow,
                SenseSplitCardWorkflow: self.split_workflow,
            }
        )
        self.context = DiscordRequestContext(
            user_id=123,
            guild_id=456,
            channel_id=789,
            profile_id="profile-a",
        )
        self.scope = DiscordEditCallbackScope(
            container=self.container,
            context=self.context,
        )
        self.state = NoteEditState(
            note_id=42,
            note_key="key",
            fields={},
            revision="test-revision",
        )

    def test_runtime_operations_forward_concrete_arguments_in_fresh_scopes(
        self,
    ) -> None:
        word_preview = object()
        self.word_audio.create_preview.return_value = word_preview
        self.word_audio.save_preview.return_value = {"Word Audio": "audio.mp3"}
        self.definitions.save.return_value = {"Definition": "reviewed"}
        self.mutations.update_image_field.return_value = "image.jpg"
        override = DefinitionOverride("reviewed", source="custom")
        word_audio = EditWordAudioGateway(**vars(self.scope))
        definitions = EditDefinitionGateway(**vars(self.scope))
        mutations = EditNoteMutationGateway(**vars(self.scope))
        identity = MutationIdentity("callback-test")

        self.assertIs(
            word_audio.create_preview(self.state, "pronunciation", context=AudioEditContext("zh", None)),
            word_preview,
        )
        self.assertEqual(
            word_audio.save_preview(
                self.state,
                word_preview,
                mutation_id=identity.operation_id,
            ),
            {"Word Audio": "audio.mp3"},
        )
        self.assertEqual(
            definitions.save(
                self.state,
                override,
                mutation_id=identity.operation_id,
            ),
            {"Definition": "reviewed"},
        )
        self.assertEqual(
            mutations.update_image_field(
                self.state,
                "Image",
                "image.jpg",
                b"image",
                mutation_id=identity.operation_id,
            ),
            "image.jpg",
        )

        self.word_audio.create_preview.assert_called_once_with(
            self.state,
            "pronunciation",
            context=AudioEditContext("zh", None),
        )
        self.word_audio.save_preview.assert_called_once_with(
            self.state,
            word_preview,
            mutation_identity=identity,
        )
        self.definitions.save.assert_called_once_with(
            self.state,
            override,
            mutation_identity=identity,
        )
        self.mutations.update_image_field.assert_called_once_with(
            self.state,
            "Image",
            "image.jpg",
            b"image",
            mutation_identity=identity,
        )
        self.assertEqual(self.container.enter_count, 4)
        self.assertEqual(self.container.exit_count, 4)
        self.assertEqual(self.container.contexts, [self.context] * 4)

    def test_split_operations_forward_typed_selection_data_in_fresh_scopes(
        self,
    ) -> None:
        preview = object()
        examples = {"sense-1": (object(),)}
        selected_examples = {"sense-1": object()}
        definition_overrides = {
            "sense-1": DefinitionOverride("reviewed", source="custom")
        }
        sense_pronunciations = {"sense-1": "reading"}
        schedule_summary = object()
        summary = object()
        self.preview_workflow.schedule_summary_for_state.return_value = schedule_summary
        self.example_workflow.fetch_examples.return_value = examples
        self.split_workflow.migrate_unsplit_rebuild_selection.return_value = summary
        self.split_workflow.migrate_unsplit_auto_split_selection.return_value = summary
        gateway = SelectiveSenseCallbackGateway(**vars(self.scope))
        dispositions = (
            AutoSplitSenseDispositionEntry(
                "sense-1",
                AutoSplitSenseDisposition.ACTIVE,
            ),
        )

        self.assertIs(
            gateway.schedule_summary_for_state(self.state),
            schedule_summary,
        )
        self.assertIs(
            gateway.fetch_split_examples(preview, ("sense-1",)),
            examples,
        )
        gateway.generate_split_llm_examples(
            preview,
            "sense-1",
            pronunciation="reading",
        )
        self.assertIs(
            gateway.migrate_unsplit_rebuild_selection(
                self.state,
                preview,
                selected_examples,
                preserve_option_id="sense-1",
                user_id=123,
                guild_id=456,
                definition_overrides=definition_overrides,
                sense_pronunciations=sense_pronunciations,
            ),
            summary,
        )
        self.assertIs(
            gateway.migrate_unsplit_auto_split_selection(
                self.state,
                preview,
                selected_examples,
                dispositions=dispositions,
                preserve_option_id="sense-1",
                user_id=123,
                guild_id=456,
                sense_pronunciations=sense_pronunciations,
            ),
            summary,
        )

        self.preview_workflow.schedule_summary_for_state.assert_called_once_with(
            self.state,
        )
        self.example_workflow.fetch_examples.assert_called_once_with(
            preview,
            ("sense-1",),
        )
        self.example_workflow.generate_llm_examples.assert_called_once_with(
            preview,
            "sense-1",
            pronunciation="reading",
        )
        self.split_workflow.migrate_unsplit_rebuild_selection.assert_called_once_with(
            self.state,
            preview,
            selected_examples,
            preserve_option_id="sense-1",
            user_id=123,
            guild_id=456,
            definition_overrides=definition_overrides,
            sense_pronunciations=sense_pronunciations,
        )
        self.split_workflow.migrate_unsplit_auto_split_selection.assert_called_once_with(
            self.state,
            preview,
            selected_examples,
            dispositions=dispositions,
            preserve_option_id="sense-1",
            user_id=123,
            guild_id=456,
            sense_pronunciations=sense_pronunciations,
        )
        self.assertEqual(self.container.enter_count, 5)
        self.assertEqual(self.container.exit_count, 5)
        self.assertEqual(self.container.contexts, [self.context] * 5)


class RecordingContainer:
    def __init__(
        self,
        dependencies: dict[type, object],
    ) -> None:
        self.dependencies = dependencies
        self.contexts: list[DiscordRequestContext] = []
        self.enter_count = 0
        self.exit_count = 0

    def __call__(self, context: dict[type, object]) -> RecordingRequestScope:
        request_context = context[DiscordRequestContext]
        if not isinstance(request_context, DiscordRequestContext):
            raise TypeError("request context is required")
        self.contexts.append(request_context)
        return RecordingRequestScope(self)


class RecordingRequestScope:
    def __init__(self, container: RecordingContainer) -> None:
        self.container = container

    def __enter__(self) -> RecordingRequestScope:
        self.container.enter_count += 1
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.container.exit_count += 1

    def get(self, dependency: type) -> object:
        try:
            return self.container.dependencies[dependency]
        except KeyError as exc:
            raise AssertionError(f"unexpected dependency: {dependency!r}") from exc


if __name__ == "__main__":
    unittest.main()
