"""Integration tests for Discord edit workflows with fake Anki clients."""

from __future__ import annotations

import base64
import hashlib
import unittest

from anki_builder_app.libs.anki_connect import AnkiNoteRepository
from anki_builder_app.libs.anki_connect.models import MediaStoreReceipt
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.deck_content.candidate_helpers import ALT_FORMS_SEPARATOR
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
)
from anki_builder_app.deck_content.templates import (
    EDIT_ACTION_REBUILD_CARD,
    CardTemplate,
    ChineseVocabTemplate,
    EditStateFieldMap,
    TemplateEditAction,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.deck_content.workflows.note_state import NoteEditState, format_edit_card
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.deck_content.workflows.note_lookup import (
    EditLookupWorkflow,
    find_notes_by_lookup_term,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import (
    EditCardView,
)
from anki_builder_app.interfaces.discord.workflows.edit_image import ImageUploadTargetView
from anki_builder_app.interfaces.discord.workflows.edit_note_selection import (
    NoteSelectMenu,
)
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.discord_callbacks import CallbackTestContainer
from tests.helpers.edit_sessions import build_edit_session_services
from tests.helpers.language_packs import chinese_language_pack
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator
from tests.helpers.repository_sessions import FixedRepositorySessions


TRAD_WUSHI = "\u52d9\u5be6"
SIMP_WUSHI = "\u52a1\u5b9e"


def _note_info(note_id: int, fields: dict[str, str]) -> dict:
    return {
        "noteId": note_id,
        "modelName": "Profile Chinese Model",
        "fields": {
            name: {"value": value}
            for name, value in fields.items()
        },
        "tags": [],
        "cards": [note_id + 1_000],
    }


class FakeAuditLogger:
    """Recording audit logger for integration repository helpers."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, event_type, *, context, details=None) -> None:
        self.events.append(
            {
                "event_type": event_type,
                "context": context,
                "details": dict(details or {}),
            }
        )


class DiscordEditWorkflowTests(unittest.TestCase):
    """Verify Discord edit workflow behavior without a real Anki server."""

    def _profile(self) -> StudyProfile:
        return StudyProfile(
            profile_id="profile-edit",
            display_name="Profile Edit",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile Edit",
            model_name="Profile Chinese Model",
        )

    def _repository(
        self,
        client: object,
        profile: StudyProfile | None = None,
    ) -> AnkiNoteRepository:
        resolved_profile = profile or self._profile()
        return AnkiNoteRepository(
            profile=resolved_profile,
            client=client,
            required_fields=ChineseVocabTemplate().required_fields,
            note_key_field=ChineseVocabTemplate().note_key_field,
            audit_logger=FakeAuditLogger(),
            audit_context=AuditContext(operation_id="test-operation", profile_id=resolved_profile.profile_id, actor_user_id=123),
            operation_id="edit-workflow-test",
        )

    def _callback_scope(
        self,
        client: object,
        sessions: EditSessionService,
        profile: StudyProfile | None = None,
        card_template: CardTemplate | None = None,
    ) -> DiscordEditCallbackScope:
        repository = self._repository(client, profile)
        query = EditNoteQueryService(
            repository_sessions=FixedRepositorySessions(repository),
            card_template=card_template or ChineseVocabTemplate(),
            language_pack=chinese_language_pack(),
        )
        dependencies: dict[type, object] = {
            EditNoteQueryService: query,
            EditNoteMutationService: EditNoteMutationService(
                repository,
                sync_coordinator=ImmediateMutationSyncCoordinator(),
            ),
            EditSessionService: sessions,
            WordAudioSessionService: WordAudioSessionService(sessions.store),
            SentenceAudioSessionService: SentenceAudioSessionService(sessions.store),
            ExamplePickerSessionService: ExamplePickerSessionService(sessions.store),
            RebuildSessionService: RebuildSessionService(sessions.store),
        }
        return DiscordEditCallbackScope(
            container=CallbackTestContainer(dependencies),
            context=DiscordRequestContext(user_id=123),
        )

    def _mutation_service(
        self,
        client: object,
        profile: StudyProfile | None = None,
    ) -> EditNoteMutationService:
        return EditNoteMutationService(
            self._repository(client, profile),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

    def _store_edit_session(
        self,
        state: NoteEditState,
    ) -> tuple[EditSessionService, EditSessionId]:
        sessions = build_edit_session_services().core
        session_id = sessions.create(state, user_id=123, guild_id=None)
        return sessions, session_id

    def test_edit_card_view_includes_rebuild_button(self) -> None:
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={},
            template_id=ChineseVocabTemplate().template_id,
        )
        sessions, session_id = self._store_edit_session(state)

        view = EditCardView(
            session_id,
            sessions=sessions,
            callback_scope=self._callback_scope(object(), sessions),
            presenter=DiscordMessagePresenter(),
        )

        labels = {getattr(child, "label", "") for child in view.children}
        self.assertIn("Rebuild Card", labels)

    def test_edit_card_view_includes_add_image_button(self) -> None:
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={},
            template_id=ChineseVocabTemplate().template_id,
        )
        sessions, session_id = self._store_edit_session(state)

        view = EditCardView(
            session_id,
            sessions=sessions,
            callback_scope=self._callback_scope(object(), sessions),
            presenter=DiscordMessagePresenter(),
        )

        labels = {getattr(child, "label", "") for child in view.children}
        self.assertTrue(any(label.endswith("Add Image") for label in labels))

    def test_edit_card_view_filters_buttons_by_template_actions(self) -> None:
        template = CardTemplate(
            template_id="rebuild-only",
            required_fields=("Expression",),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
            edit_actions=(
                TemplateEditAction(EDIT_ACTION_REBUILD_CARD, "Rebuild Card", ("Expression",)),
            ),
            rebuild_enabled=True,
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={"Expression": "custom-expression"},
            template_id=template.template_id,
        )
        sessions, session_id = self._store_edit_session(state)

        view = EditCardView(
            session_id,
            sessions=sessions,
            callback_scope=self._callback_scope(
                object(),
                sessions,
                card_template=template,
            ),
            presenter=DiscordMessagePresenter(),
        )

        custom_ids = {getattr(child, "custom_id", "") for child in view.children}
        self.assertEqual(custom_ids, {EDIT_ACTION_REBUILD_CARD})

    def test_edit_card_view_hides_rebuild_action_without_template_opt_in(self) -> None:
        template = CardTemplate(
            template_id="unsupported-rebuild",
            required_fields=("Expression",),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
            edit_actions=(
                TemplateEditAction(EDIT_ACTION_REBUILD_CARD, "Rebuild Card", ("Expression",)),
            ),
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={"Expression": "custom-expression"},
            template_id=template.template_id,
        )
        sessions, session_id = self._store_edit_session(state)

        view = EditCardView(
            session_id,
            sessions=sessions,
            callback_scope=self._callback_scope(
                object(),
                sessions,
                card_template=template,
            ),
            presenter=DiscordMessagePresenter(),
        )

        custom_ids = {getattr(child, "custom_id", "") for child in view.children}
        self.assertNotIn(EDIT_ACTION_REBUILD_CARD, custom_ids)

    def test_note_select_uses_template_definition_field_for_description(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Expression", "Meaning"),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
            definition_field="Meaning",
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={"Expression": "custom-expression", "Meaning": "custom meaning"},
            template_id=template.template_id,
        )
        sessions, session_id = self._store_edit_session(state)

        menu = NoteSelectMenu(
            (session_id,),
            sessions=sessions,
            callback_scope=self._callback_scope(
                object(),
                sessions,
                card_template=template,
            ),
            presenter=DiscordMessagePresenter(),
            view_factory=EditCardView,
        )

        self.assertEqual(menu.options[0].description, "custom meaning")

    def test_image_upload_targets_come_from_template_image_fields(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Expression", "CoverImage"),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
            image_fields=(("Cover", "CoverImage"),),
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={"Expression": "custom-expression"},
            template_id=template.template_id,
        )
        sessions, session_id = self._store_edit_session(state)

        view = ImageUploadTargetView(
            session_id,
            edit_message=object(),
            sessions=sessions,
            callback_scope=self._callback_scope(
                object(),
                sessions,
                card_template=template,
            ),
            presenter=DiscordMessagePresenter(),
            view_factory=EditCardView,
        )

        self.assertEqual([(child.label, child.field_name) for child in view.children], [("Cover Image", "CoverImage")])

    def test_edit_mutation_service_writes_fields_through_injected_client(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.calls: list[tuple[str, object]] = []
                self.fields = {"Audio": ""}

            def invoke(self, action: str, params: dict | None = None) -> list:
                self.calls.append((action, params or {}))
                if action == "notesInfo":
                    return [_note_info(42, self.fields)]
                return []

            def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
                self.fields.update(fields)
                self.calls.append(("update_note_fields", {"note_id": note_id, "fields": fields}))

            def sync_full(self) -> None:
                self.calls.append(("sync", {}))
        client = FakeClient()
        mutations = self._mutation_service(client)
        state = NoteEditState(
            note_id=42,
            note_key="key",
            fields=dict(client.fields),
            revision=note_revision_from_info(_note_info(42, client.fields)),
            template_id=ChineseVocabTemplate().template_id,
        )
        mutations.update_fields(
            state,
            {"Audio": "[sound:word.mp3]"},
            mutation_identity=MutationIdentity("edit-fields-integration"),
        )

        self.assertEqual(
            client.calls,
            [
                ("sync", {}),
                ("notesInfo", {"notes": [42]}),
                ("update_note_fields", {"note_id": 42, "fields": {"Audio": "[sound:word.mp3]"}}),
                ("notesInfo", {"notes": [42]}),
                ("sync", {}),
            ],
        )

    def test_edit_mutation_service_writes_images_through_injected_client(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.calls: list[tuple[str, object]] = []
                self.fields = {"Image": ""}

            def invoke(self, action: str, params: dict | None = None) -> list:
                self.calls.append((action, params or {}))
                if action == "notesInfo":
                    return [_note_info(42, self.fields)]
                return []

            def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
                self.fields.update(fields)
                self.calls.append(("update_note_fields", {"note_id": note_id, "fields": fields}))

            def store_media_data(
                self,
                filename: str,
                data: str,
            ) -> MediaStoreReceipt:
                content = base64.b64decode(data, validate=True)
                self.calls.extend(
                    [
                        ("retrieveMediaFile", {"filename": filename}),
                        (
                            "storeMediaFile",
                            {
                                "filename": filename,
                                "data": data,
                                "deleteExisting": False,
                            },
                        ),
                        ("retrieveMediaFile", {"filename": filename}),
                    ]
                )
                return MediaStoreReceipt(
                    filename=filename,
                    size=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    absent_at_preflight=True,
                )

            def sync_full(self) -> None:
                self.calls.append(("sync", {}))
        client = FakeClient()
        mutations = self._mutation_service(client)
        state = NoteEditState(
            note_id=42,
            note_key="key",
            fields=dict(client.fields),
            revision=note_revision_from_info(_note_info(42, client.fields)),
            template_id=ChineseVocabTemplate().template_id,
        )
        result = mutations.update_image_field(
            state,
            "Image",
            "cover.png",
            b"image-bytes",
            mutation_identity=MutationIdentity("edit-image-integration"),
        )

        self.assertEqual(result.fields, {"Image": '<img src="cover.png">'})
        self.assertEqual(
            client.calls,
            [
                ("sync", {}),
                ("notesInfo", {"notes": [42]}),
                ("retrieveMediaFile", {"filename": "cover.png"}),
                (
                    "storeMediaFile",
                    {
                        "filename": "cover.png",
                        "data": "aW1hZ2UtYnl0ZXM=",
                        "deleteExisting": False,
                    },
                ),
                ("retrieveMediaFile", {"filename": "cover.png"}),
                ("update_note_fields", {"note_id": 42, "fields": {"Image": '<img src="cover.png">'}}),
                ("notesInfo", {"notes": [42]}),
                ("sync", {}),
            ],
        )

    def test_find_notes_uses_template_lookup_fields(self) -> None:
        calls: list[tuple[str, dict]] = []

        class FakeClient:
            def invoke(self, action: str, params: dict) -> list:
                calls.append((action, params))
                if action == "findNotes" and "Traditional" in params["query"]:
                    return [1]
                if action == "findNotes" and "Simplified" in params["query"]:
                    return [1, 2]
                if action == "notesInfo":
                    return [
                        {
                            "noteId": note_id,
                            "fields": {
                                "NoteKey": {"value": f"key-{note_id}"},
                                "Traditional": {"value": TRAD_WUSHI},
                                "Simplified": {"value": SIMP_WUSHI},
                                "POS": {"value": "Adj"},
                                "Pinyin": {"value": "wu4 shi2"},
                            },
                        }
                        for note_id in params["notes"]
                    ]
                return []

        states = find_notes_by_lookup_term(
            SIMP_WUSHI,
            repository=self._repository(FakeClient()),
            card_template=ChineseVocabTemplate(),
            language_pack=chinese_language_pack(),
        )

        queries = [params["query"] for action, params in calls if action == "findNotes"]
        notes_info_params = [params for action, params in calls if action == "notesInfo"]
        self.assertTrue(any("Traditional" in query for query in queries))
        self.assertTrue(any("Simplified" in query for query in queries))
        self.assertEqual(notes_info_params[0]["notes"], [1, 2])
        self.assertEqual([state.note_id for state in states], [1, 2])

    def test_find_notes_uses_alt_form_lookup_field(self) -> None:
        calls: list[tuple[str, dict]] = []
        query_word = "\u88cf\u810a"
        canonical_word = "\u91cc\u808c"
        alt_forms = "\u88cf\u810a  /  \u91cc\u810a"

        class FakeClient:
            def invoke(self, action: str, params: dict) -> list:
                calls.append((action, params))
                if action == "findNotes" and "AltForms" in params["query"]:
                    return [3]
                if action == "findNotes":
                    return []
                if action == "notesInfo":
                    return [
                        {
                            "noteId": 3,
                            "fields": {
                                "NoteKey": {"value": "key-3"},
                                "Traditional": {"value": canonical_word},
                                "Simplified": {"value": ""},
                                "POS": {"value": "Noun"},
                                "Pinyin": {"value": "li3 ji2"},
                                "AltForms": {"value": alt_forms},
                            },
                        }
                    ]
                return []

        states = find_notes_by_lookup_term(
            query_word,
            repository=self._repository(FakeClient()),
            card_template=ChineseVocabTemplate(),
            language_pack=chinese_language_pack(),
        )

        queries = [params["query"] for action, params in calls if action == "findNotes"]
        self.assertTrue(any("AltForms" in query for query in queries))
        self.assertEqual([state.note_id for state in states], [3])
        self.assertEqual(states[0].fields["AltForms"], alt_forms)


    def test_edit_lookup_workflow_uses_profile_deck_and_model_name(self) -> None:
        calls: list[tuple[str, dict]] = []

        class FakeClient:
            def invoke(self, action: str, params: dict) -> list:
                calls.append((action, params))
                if action == "findNotes" and "Traditional" in params["query"]:
                    return [10]
                if action == "findNotes":
                    return []
                if action == "notesInfo":
                    return [
                        {
                            "noteId": 10,
                            "fields": {
                                "NoteKey": {"value": "profile-key"},
                                "Traditional": {"value": TRAD_WUSHI},
                                "Simplified": {"value": SIMP_WUSHI},
                                "POS": {"value": "Adj"},
                                "Pinyin": {"value": "wu4 shi2"},
                            },
                        }
                    ]
                return []

        profile = StudyProfile(
            profile_id="profile-edit",
            display_name="Profile Edit",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile Edit",
            model_name="Profile Chinese Model",
        )
        workflow = EditLookupWorkflow(
            profile=profile,
            repository=self._repository(FakeClient(), profile),
            card_template=ChineseVocabTemplate(),
            language_pack=chinese_language_pack(),
        )
        states = workflow.find_notes_by_lookup_term(TRAD_WUSHI)

        queries = [params["query"] for action, params in calls if action == "findNotes"]
        self.assertTrue(all('deck:"Chinese::Profile Edit"' in query for query in queries))
        self.assertTrue(all('note:"Profile Chinese Model"' in query for query in queries))
        self.assertEqual([state.note_id for state in states], [10])

    def test_edit_lookup_workflow_uses_card_template_lookup_and_state_fields(self) -> None:
        calls: list[tuple[str, dict]] = []

        class FakeClient:
            def invoke(self, action: str, params: dict) -> list:
                calls.append((action, params))
                if action == "findNotes" and "Aliases" in params["query"]:
                    return [10]
                if action == "findNotes":
                    return []
                if action == "notesInfo":
                    return [
                        {
                            "noteId": 10,
                            "fields": {
                                "Key": {"value": "custom-key"},
                                "Expression": {"value": "canonical-expression"},
                                "Reading": {"value": "custom-reading"},
                                "PartOfSpeech": {"value": "Adj"},
                                "Pronunciation": {"value": "custom-pronunciation"},
                                "Aliases": {"value": f"{TRAD_WUSHI}{ALT_FORMS_SEPARATOR}alias-two"},
                            },
                        }
                    ]
                return []

        profile = StudyProfile(
            profile_id="profile-edit",
            display_name="Profile Edit",
            anki_runtime_id="primary",
            deck_name="Chinese::Profile Edit",
            model_name="Profile Chinese Model",
            card_template_id="custom-template",
        )
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Expression", "Reading", "Aliases"),
            note_key_field="Key",
            lookup_fields=("Expression", "Aliases"),
            edit_state_fields=EditStateFieldMap(
                primary="Expression",
                secondary="Reading",
                part_of_speech="PartOfSpeech",
                pronunciation="Pronunciation",
            ),
            multi_value_lookup_fields=("Aliases",),
        )
        workflow = EditLookupWorkflow(
            profile=profile,
            repository=self._repository(FakeClient(), profile),
            card_template=template,
            language_pack=chinese_language_pack(),
        )

        states = workflow.find_notes_by_lookup_term(TRAD_WUSHI)

        queries = [params["query"] for action, params in calls if action == "findNotes"]
        self.assertTrue(any(f'Expression:"{TRAD_WUSHI}"' in query for query in queries))
        self.assertTrue(any(f'Aliases:"{TRAD_WUSHI}"' in query for query in queries))
        self.assertFalse(any("Traditional" in query for query in queries))
        self.assertEqual([state.note_id for state in states], [10])
        self.assertEqual(states[0].note_key, "custom-key")
        values = states[0].template_values(template)
        self.assertEqual(values.primary, "canonical-expression")
        self.assertEqual(values.secondary, "custom-reading")
        self.assertEqual(values.part_of_speech, "Adj")
        self.assertEqual(values.pronunciation, "custom-pronunciation")
        self.assertEqual(states[0].profile_id, "profile-edit")
        self.assertEqual(states[0].template_id, "custom-template")
        self.assertEqual(states[0].display_label, "canonical-expression (custom-reading)")
        self.assertIn("canonical-expression", format_edit_card(states[0], template))

if __name__ == "__main__":
    unittest.main()
