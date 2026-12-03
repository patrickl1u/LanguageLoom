"""Tests for note editing and Anki media routes."""

from __future__ import annotations

from pathlib import Path
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from anki_builder_app.deck_content.workflows.browse_notes import BrowseNotesWorkflow
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.mutation_results import MutationIdentity
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.interfaces.web import note_routes
from anki_builder_app.interfaces.web.media_tokens import WebMediaTokenRepository


class NoteRouteTests(unittest.TestCase):
    def test_router_owns_complete_note_editing_surface(self) -> None:
        self.assertEqual(
            [route.path for route in note_routes.router.routes],
            [
                "/anki-media/{token}",
                "/notes/{note_id}",
                "/notes/{note_id}",
                "/notes/{note_id}/redo-word-audio",
                "/notes/{note_id}/redo-sentence-audio",
                "/notes/{note_id}/image",
                "/notes/{note_id}/rebuild",
                "/notes/{note_id}/rebuild/confirm",
                "/notes/{note_id}/rebuild/cancel",
            ],
        )

    def test_media_response_uses_injected_token_and_profile_scoped_repository(self) -> None:
        request = SimpleNamespace()
        media_tokens = WebMediaTokenRepository()
        token = media_tokens.register_anki("target", "word.mp3")
        dependencies = SimpleNamespace(media_tokens=media_tokens)
        repository = Mock()
        repository.retrieve_media_file.return_value = b"audio"
        scope = _Scope({AnkiNoteRepository: repository})

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies) as resolve,
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
        ):
            response = note_routes.anki_media(request, token)

        resolve.assert_called_once_with(request)
        repository.retrieve_media_file.assert_called_once_with("word.mp3")
        self.assertEqual(response.body, b"audio")
        self.assertEqual(response.media_type, "audio/mpeg")

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            self.assertRaises(HTTPException) as raised,
        ):
            note_routes.anki_media(request, "missing")
        self.assertEqual(raised.exception.status_code, 404)

    def test_edit_page_resolves_dependencies_once_and_renders_runtime_state(self) -> None:
        request = SimpleNamespace(query_params={"study_target": "target"})
        dependencies = SimpleNamespace(media_tokens=WebMediaTokenRepository())
        query = Mock()
        query.card_template = object()
        state = SimpleNamespace(fields={"Word": "term"})
        browse = Mock()
        browse.note.return_value = state
        scope = _Scope({EditNoteQueryService: query, BrowseNotesWorkflow: browse})
        response = object()

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies) as resolve,
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "audio_previews", return_value=[{"label": "Word"}]),
            patch.object(note_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs) as context,
            patch.object(
                note_routes.templates,
                "TemplateResponse",
                return_value=response,
            ),
        ):
            rendered = note_routes.edit_note_page(request, 42, deck="Selected", message="ready")

        self.assertIs(rendered, response)
        resolve.assert_called_once_with(request)
        self.assertIs(context.call_args.kwargs["state"], state)
        self.assertEqual(context.call_args.kwargs["selected_target_id"], "target")
        self.assertEqual(context.call_args.kwargs["selected_deck"], "Selected")
        browse.note.assert_called_once_with(42, "Selected")

    def test_edit_page_contains_target_resolution_failures(self) -> None:
        request = SimpleNamespace(query_params={})
        dependencies = SimpleNamespace()

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                side_effect=ValueError("unknown target"),
            ),
            patch.object(note_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs),
            patch.object(note_routes.templates, "TemplateResponse") as template,
        ):
            note_routes.edit_note_page(request, 42)

        self.assertEqual(template.call_args.kwargs["status_code"], 404)
        self.assertEqual(
            template.call_args.args[2]["error"],
            "unknown target",
        )

    def test_edit_page_resolves_current_and_expired_rebuild_previews(self) -> None:
        request = SimpleNamespace(query_params={"study_target": "target"})
        preview = _rebuild_preview()
        rebuild_previews = Mock()
        rebuild_previews.resolve.side_effect = (
            SimpleNamespace(preview=preview),
            None,
        )
        dependencies = SimpleNamespace(
            media_tokens=WebMediaTokenRepository(),
            rebuild_previews=rebuild_previews,
            web_config=object(),
        )
        query = Mock()
        query.card_template = object()
        state = SimpleNamespace(fields={"Definition": "old"})
        browse = Mock()
        browse.note.return_value = state
        scope = _Scope({EditNoteQueryService: query, BrowseNotesWorkflow: browse})

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "audio_previews", return_value=[]),
            patch.object(note_routes, "web_session_id", return_value="session"),
            patch.object(note_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs),
            patch.object(
                note_routes.templates,
                "TemplateResponse",
                side_effect=lambda request, name, context, **kwargs: context,
            ),
        ):
            current = note_routes.edit_note_page(
                request,
                42,
                deck="Deck",
                rebuild_token="current",
            )
            expired = note_routes.edit_note_page(
                request,
                42,
                deck="Deck",
                rebuild_token="expired",
            )

        self.assertEqual(current["rebuild_preview"]["token"], "current")
        self.assertIsNone(expired["rebuild_preview"])
        self.assertIn("expired", expired["error"])
        self.assertEqual(rebuild_previews.resolve.call_count, 2)

    def test_audio_and_rebuild_actions_use_narrow_profile_scoped_services(self) -> None:
        request = SimpleNamespace()
        rebuild_previews = Mock()
        rebuild_previews.register.return_value = "preview-token"
        dependencies = SimpleNamespace(
            rebuild_previews=rebuild_previews,
            web_config=object(),
        )
        word_audio = Mock()
        sentence_audio = Mock()
        rebuild = Mock()
        state = Mock(fields={"Example": "<b>sentence</b>"})
        state.revision = "revision-42"
        rebuild_preview = object()
        rebuild.create_preview.return_value = rebuild_preview
        browse = Mock()
        browse.note.return_value = state
        scope = _Scope(
            {
                EditWordAudioService: word_audio,
                EditSentenceAudioService: sentence_audio,
                EditRebuildService: rebuild,
                BrowseNotesWorkflow: browse,
            }
        )

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "web_session_id", return_value="session"),
        ):
            word_response = note_routes.redo_word_audio(
                request,
                42,
                pronunciation_text="override",
                study_target="target",
                deck="Selected",
            )
            sentence_response = note_routes.redo_sentence_audio(
                request,
                42,
                sentence_text="",
                study_target="target",
                deck="Selected",
            )
            rebuild_response = note_routes.rebuild_note(
                request,
                42,
                study_target="target",
                deck="Selected",
            )

        word_audio.regenerate.assert_called_once_with(
            state,
            "override",
            mutation_identity=scope.mutation_identity,
        )
        sentence_audio.regenerate.assert_called_once_with(
            state,
            "",
            mutation_identity=scope.mutation_identity,
        )
        rebuild.create_preview.assert_called_once_with(state)
        rebuild.save_preview.assert_not_called()
        rebuild_previews.register.assert_called_once_with(
            session_id="session",
            profile_id="target",
            deck_name="Selected",
            note_id=42,
            note_revision="revision-42",
            preview=rebuild_preview,
            discard_preview=rebuild.discard_preview,
        )
        self.assertEqual(browse.note.call_args_list[0].args, (42, "Selected"))
        self.assertEqual(browse.note.call_count, 3)
        self.assertIn("Word+audio+regenerated", word_response.headers["location"])
        self.assertIn("Sentence+audio+regenerated", sentence_response.headers["location"])
        self.assertIn("Rebuild+preview+ready", rebuild_response.headers["location"])
        self.assertIn("rebuild_token=preview-token", rebuild_response.headers["location"])

    def test_rebuild_confirmation_and_cancellation_consume_owned_preview(self) -> None:
        request = SimpleNamespace()
        state = SimpleNamespace(revision="revision-42")
        preview = _rebuild_preview()
        reference = SimpleNamespace(preview=preview, note_revision="revision-42")
        rebuild = Mock()
        browse = Mock()
        browse.note.return_value = state
        rebuild_previews = Mock()
        rebuild_previews.consume.return_value = reference
        dependencies = SimpleNamespace(
            rebuild_previews=rebuild_previews,
            web_config=object(),
        )
        scope = _Scope(
            {EditRebuildService: rebuild, BrowseNotesWorkflow: browse}
        )

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "web_session_id", return_value="session"),
        ):
            confirmed = note_routes.confirm_rebuild_note(
                request,
                42,
                rebuild_token="token",
                preserve_definition=True,
                study_target="target",
                deck="Selected",
            )
            cancelled = note_routes.cancel_rebuild_note(
                request,
                42,
                rebuild_token="token",
                study_target="target",
                deck="Selected",
            )

        self.assertEqual(rebuild_previews.consume.call_count, 2)
        rebuild_previews.consume.assert_called_with(
            "token",
            session_id="session",
            profile_id="target",
            deck_name="Selected",
            note_id=42,
        )
        rebuild.save_preview.assert_called_once_with(
            state,
            preview,
            preserve_definition=True,
            mutation_identity=scope.mutation_identity,
        )
        rebuild.discard_preview.assert_called_once_with(preview)
        self.assertIn("Card+rebuilt", confirmed.headers["location"])
        self.assertIn("Rebuild+preview+discarded", cancelled.headers["location"])

    def test_note_and_filename_helpers_normalize_browser_input(self) -> None:
        updates = note_routes._field_updates(
            {"field:A": "one", "field:B": "three", "field:C": "new"},
            {"A": "one", "B": "2"},
            ("A", "B", "Missing"),
        )

        self.assertEqual(updates, {"B": "three"})
        self.assertEqual(note_routes._note_path(7), "/notes/7")
        self.assertEqual(
            note_routes._note_path(7, " target "),
            "/notes/7?study_target=target",
        )
        self.assertEqual(
            note_routes._note_path(7, "target", " Deck & Child "),
            "/notes/7?study_target=target&deck=Deck+%26+Child",
        )
        self.assertEqual(
            note_routes._browse_path("target", "Deck & Child"),
            "/browse?study_target=target&deck=Deck+%26+Child",
        )
        self.assertEqual(
            note_routes._note_path(7, "target", "Deck", "token"),
            "/notes/7?study_target=target&deck=Deck&rebuild_token=token",
        )
        self.assertEqual(
            note_routes._safe_media_filename("../unsafe name?.mp3", b"audio"),
            f"image-{hashlib.sha256(b'audio').hexdigest()}.mp3",
        )
        self.assertTrue(note_routes._safe_media_filename("...", b"image").endswith(".bin"))
        self.assertNotEqual(
            note_routes._safe_media_filename("image.png", b"one"),
            note_routes._safe_media_filename("image.png", b"two"),
        )

        preview_context = note_routes._rebuild_preview_context(
            SimpleNamespace(fields={"Definition": "<b>old</b>", "Same": "value"}),
            RebuildPreview(
                field_updates=(("Definition", "<i>new</i>"), ("Same", "value")),
                word_audio_path=Path("word.mp3"),
                sentence_audio_path=None,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(AltFormPatch("variant", ("canonical",)),),
            ),
            "token",
        )
        self.assertEqual(
            preview_context["changes"],
            [{"field_name": "Definition", "before": "old", "after": "new"}],
        )
        self.assertTrue(preview_context["word_audio_ready"])
        self.assertFalse(preview_context["sentence_audio_ready"])
        self.assertEqual(preview_context["alt_form_patch_count"], 1)

    def test_rebuild_actions_reject_missing_or_reused_preview_tokens(self) -> None:
        request = SimpleNamespace()
        rebuild = Mock()
        browse = Mock()
        browse.note.return_value = SimpleNamespace(revision="revision-42")
        rebuild_previews = Mock()
        rebuild_previews.consume.return_value = None
        dependencies = SimpleNamespace(
            rebuild_previews=rebuild_previews,
            web_config=object(),
        )
        scope = _Scope(
            {EditRebuildService: rebuild, BrowseNotesWorkflow: browse}
        )

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "web_session_id", return_value="session"),
        ):
            confirmed = note_routes.confirm_rebuild_note(
                request,
                42,
                rebuild_token="used",
                preserve_definition=False,
                study_target="target",
                deck="Deck",
            )
            cancelled = note_routes.cancel_rebuild_note(
                request,
                42,
                rebuild_token="used",
                study_target="target",
                deck="Deck",
            )

        self.assertIn("already+used", confirmed.headers["location"])
        self.assertIn("already+used", cancelled.headers["location"])
        rebuild.save_preview.assert_not_called()
        rebuild.discard_preview.assert_not_called()

    def test_rebuild_confirmation_rejects_note_changed_after_preview(self) -> None:
        request = SimpleNamespace()
        rebuild = Mock()
        browse = Mock()
        browse.note.return_value = SimpleNamespace(revision="current-revision")
        rebuild_previews = Mock()
        rebuild_previews.consume.return_value = SimpleNamespace(
            preview=_rebuild_preview(),
            note_revision="preview-revision",
        )
        dependencies = SimpleNamespace(
            rebuild_previews=rebuild_previews,
            web_config=object(),
        )
        scope = _Scope(
            {EditRebuildService: rebuild, BrowseNotesWorkflow: browse}
        )

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "web_session_id", return_value="session"),
        ):
            response = note_routes.confirm_rebuild_note(
                request,
                42,
                rebuild_token="token",
                study_target="target",
                deck="Deck",
            )

        self.assertIn("note+changed", response.headers["location"])
        rebuild.save_preview.assert_not_called()
        rebuild.discard_preview.assert_called_once()

    def test_rebuild_registration_failure_discards_generated_preview(self) -> None:
        request = SimpleNamespace()
        preview = _rebuild_preview()
        rebuild = Mock()
        rebuild.create_preview.return_value = preview
        browse = Mock()
        browse.note.return_value = SimpleNamespace(revision="revision-42")
        rebuild_previews = Mock()
        rebuild_previews.register.side_effect = ValueError("missing session")
        dependencies = SimpleNamespace(
            rebuild_previews=rebuild_previews,
            web_config=object(),
        )
        scope = _Scope(
            {EditRebuildService: rebuild, BrowseNotesWorkflow: browse}
        )

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes, "web_session_id", return_value=""),
        ):
            response = note_routes.rebuild_note(
                request,
                42,
                study_target="target",
                deck="Deck",
            )

        rebuild.discard_preview.assert_called_once_with(preview)
        self.assertIn("missing+session", response.headers["location"])

    def test_missing_note_and_action_failures_use_owned_error_responses(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace()
        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                side_effect=RuntimeError("offline"),
            ),
        ):
            word = note_routes.redo_word_audio(
                request,
                42,
                study_target="target",
                deck="",
            )
            sentence = note_routes.redo_sentence_audio(
                request,
                42,
                study_target="target",
                deck="",
            )
            rebuilt = note_routes.rebuild_note(
                request,
                42,
                study_target="target",
                deck="",
            )

        self.assertIn("Audio+failed%3A+offline", word.headers["location"])
        self.assertIn("Sentence+audio+failed%3A+offline", sentence.headers["location"])
        self.assertIn("Rebuild+failed%3A+offline", rebuilt.headers["location"])


class AsyncNoteRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_upload_is_bounded_and_does_not_enter_mutation_scope(self):
        for content in (b"", b"12345"):
            with self.subTest(content=content), patch.object(note_routes, "MAX_SYNCABLE_MEDIA_BYTES", 3), patch(
                "anki_builder_app.libs.anki_connect.media.MAX_SYNCABLE_MEDIA_BYTES", 3,
            ), patch.object(note_routes, "_update_note_image") as write:
                upload = _Upload("image.png", content)
                upload.read = unittest.mock.AsyncMock(side_effect=upload.read)
                result = await note_routes.update_note_image(
                    SimpleNamespace(), 7, "Image", upload, "target", "deck",
                )
                upload.read.assert_awaited_once_with(4)
                write.assert_not_called()
                self.assertIn("Image+update+failed", result.headers["location"])

    async def test_field_and_image_updates_require_target_ownership(self) -> None:
        dependencies = SimpleNamespace()
        query = Mock()
        query.card_template = SimpleNamespace(required_fields=("A", "B"))
        mutations = Mock()
        state = SimpleNamespace(
            fields={"A": "one", "B": "two"},
            revision="revision-42",
        )
        browse = Mock()
        browse.note.return_value = state
        scope = _Scope(
            {
                EditNoteQueryService: query,
                EditNoteMutationService: mutations,
                BrowseNotesWorkflow: browse,
            }
        )
        request = _FormRequest(
            {
                "study_target": "target",
                "deck": "Selected",
                "field:A": "updated",
                "field:B": "two",
            }
        )
        upload = _Upload("unsafe image?.png", b"image-bytes")

        with (
            patch.object(note_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                note_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target", deck_name="Deck"),
            ),
            patch.object(note_routes, "workflow_scope", return_value=scope),
            patch.object(note_routes.asyncio, "to_thread", _immediate_to_thread),
        ):
            field_response = await note_routes.update_note(request, 42)
            image_response = await note_routes.update_note_image(
                request,
                42,
                field_name="Image",
                image=upload,
                study_target="target",
                deck="Selected",
            )

        mutations.update_fields.assert_called_once_with(
            state,
            {"A": "updated"},
            mutation_identity=scope.mutation_identity,
        )
        mutations.update_image_field.assert_called_once_with(
            state,
            "Image",
            f"image-{hashlib.sha256(b'image-bytes').hexdigest()}.png",
            b"image-bytes",
            mutation_identity=scope.mutation_identity,
        )
        self.assertEqual(browse.note.call_count, 2)
        browse.note.assert_called_with(42, "Selected")
        self.assertIn("Fields+updated", field_response.headers["location"])
        self.assertIn("Image+updated", image_response.headers["location"])


class _Scope:
    def __init__(self, dependencies: dict[type, object]) -> None:
        self.dependencies = dependencies
        self.mutation_identity = MutationIdentity("web-test")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def get(self, dependency):
        if dependency is MutationIdentity:
            return self.mutation_identity
        return self.dependencies[dependency]


class _FormRequest:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    async def form(self) -> dict[str, str]:
        return self.values


class _Upload:
    def __init__(self, filename: str, content: bytes) -> None:
        self.filename = filename
        self.content = content

    async def read(self, size: int = -1) -> bytes:
        return self.content if size < 0 else self.content[:size]


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


def _rebuild_preview() -> RebuildPreview:
    return RebuildPreview(
        field_updates=(("Definition", "new"),),
        word_audio_path=None,
        sentence_audio_path=None,
        original_word_audio_field="",
        original_sentence_audio_field="",
        alt_form_patches=(),
    )


if __name__ == "__main__":
    unittest.main()
