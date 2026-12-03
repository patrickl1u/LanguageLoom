"""Tests for web translation and pronunciation routes."""

from __future__ import annotations
from tests.helpers.translation import translation_languages, language_info, spanish_translation_language
from anki_builder_app.content.translation import TranslationLanguageRegistry, TranslationResult, TranslationReading

import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from anki_builder_app.content.translation import TranslationAudioService, TranslationWorkflow
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.interfaces.web import translation_routes
from anki_builder_app.interfaces.web.media_tokens import WebMediaTokenRepository


class TranslationRouteTests(unittest.TestCase):
    def test_router_owns_complete_translation_surface(self) -> None:
        self.assertEqual(
            [route.path for route in translation_routes.router.routes],
            [
                "/translate",
                "/translate",
                "/translate/correct",
                "/translate/add",
                "/translate/pronunciation",
                "/preview-media/{token}",
            ],
        )

    def test_empty_messages_render_owned_validation_response(self) -> None:
        request = _request()
        response = object()

        with patch.object(
            translation_routes,
            "_render_translator_action",
            return_value=response,
        ) as render:
            translated = translation_routes.translate_submit(request, message_text="   ")
            added = translation_routes.add_translation_to_anki(
                request,
                source_text_for_anki=" ",
            )
            pronunciation = translation_routes.translation_pronunciation(
                request,
                source_text_for_anki="\t",
            )

        self.assertIs(translated, response)
        self.assertIs(added, response)
        self.assertIs(pronunciation, response)
        self.assertEqual(render.call_count, 3)
        self.assertTrue(all(call.kwargs["status_code"] == 400 for call in render.call_args_list))

    def test_page_renders_active_language_from_typed_dependencies(self) -> None:
        request = _request()
        dependencies = SimpleNamespace(web_config=SimpleNamespace(session_cookie_name="session"))
        response = object()

        with (
            patch.object(translation_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                translation_routes,
                "_active_translation_language",
                return_value="ja",
            ),
            patch.object(
                translation_routes,
                "page_context",
                side_effect=lambda *args, **kwargs: {**kwargs, "selected_profile_id": "target"},
            ) as context,
            patch.object(
                translation_routes.templates,
                "TemplateResponse",
                return_value=response,
            ) as template,
        ):
            rendered = translation_routes.translate_page(request, message="ready")

        self.assertIs(rendered, response)
        self.assertEqual(context.call_args.kwargs["selected_language"], "ja")
        self.assertEqual(template.call_args.args[1], "translate.html")

    def test_submit_translates_with_application_workflow_and_resolved_target(self) -> None:
        request = _request()
        result = TranslationResult(
            source_language=language_info("en"), target_language=language_info("ja"),
            study_language=language_info("ja"), translated_text="こんにちは",
            source_text_for_anki="こんにちは", reading=TranslationReading("こんにちは", "こんにちは"),
        )
        workflow = Mock()
        workflow.translate_message.return_value = result
        dependencies = _dependencies(application_container=_ApplicationContainer(workflow))
        response = object()

        with (
            patch.object(translation_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                translation_routes,
                "resolve_profile_for_language",
                return_value=SimpleNamespace(profile_id="japanese"),
            ) as resolve_profile,
            patch.object(
                translation_routes.templates,
                "TemplateResponse",
                return_value=response,
            ) as template,
        ):
            rendered = translation_routes.translate_submit(
                request,
                message_text=" hello ",
                study_target="japanese",
                target_language="ja",
            )

        self.assertIs(rendered, response)
        resolve_profile.assert_called_once_with(
            request,
            dependencies,
            "ja",
            "japanese",
        )
        workflow.translate_message.assert_called_once_with("hello", "ja")
        self.assertEqual(template.call_args.args[1], "_translator_turn.html")
        self.assertEqual(template.call_args.args[2]["study_target_id"], "japanese")
        self.assertEqual(template.call_args.args[2]["web_csrf_token"], "csrf-token")

    def test_add_translation_uses_profile_scoped_add_workflow(self) -> None:
        request = _request()
        workflow = Mock()
        workflow.upsert.return_value = object()
        scope = _WorkflowScope({AddCardsWorkflow: workflow})
        dependencies = _dependencies()
        response = object()

        with (
            patch.object(translation_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                translation_routes,
                "resolve_translation_profile",
                return_value=SimpleNamespace(profile_id="japanese"),
            ),
            patch.object(translation_routes, "effective_profile_language", return_value="ja"),
            patch.object(translation_routes, "workflow_scope", return_value=scope) as workflow_scope,
            patch.object(translation_routes, "render_summary", return_value="Added one"),
            patch.object(
                translation_routes,
                "_render_translator_action",
                return_value=response,
            ) as render,
        ):
            rendered = translation_routes.add_translation_to_anki(
                request,
                source_text_for_anki=" cat ",
                card_language_code="ja",
                study_target="japanese",
            )

        self.assertIs(rendered, response)
        workflow_scope.assert_called_once_with(
            request,
            dependencies,
            profile_id="japanese",
        )
        workflow.upsert.assert_called_once_with("cat", 7, None)
        render.assert_called_once_with(request, "Added one", "success")

    def test_pronunciation_registers_generated_media_with_injected_repository(self) -> None:
        request = _request()
        repository = WebMediaTokenRepository()
        dependencies = _dependencies(media_tokens=repository)
        response = object()

        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / "preview.mp3"
            audio_path.write_bytes(b"audio")
            audio_service = Mock()
            audio_service.synthesize_pronunciation.return_value = ("[sound:preview.mp3]", audio_path)
            scope = _WorkflowScope({TranslationAudioService: audio_service})
            with (
                patch.object(translation_routes, "web_dependencies", return_value=dependencies),
                patch.object(
                    translation_routes,
                    "resolve_translation_profile",
                    return_value=SimpleNamespace(profile_id="japanese"),
                ),
                patch.object(translation_routes, "effective_profile_language", return_value="ja"),
                patch.object(translation_routes, "workflow_scope", return_value=scope),
                patch.object(
                    translation_routes.templates,
                    "TemplateResponse",
                    return_value=response,
                ) as template,
            ):
                rendered = translation_routes.translation_pronunciation(
                    request,
                    source_text_for_anki=" cat ",
                    card_language_code="ja",
                    study_target="japanese",
                )

            preview_url = template.call_args.args[2]["preview_url"]
            token = preview_url.rsplit("/", 1)[-1]
            registered_path = repository.preview_path(token)

        self.assertIs(rendered, response)
        audio_service.synthesize_pronunciation.assert_called_once_with("cat", "ja")
        self.assertEqual(registered_path, audio_path)

    def test_action_message_normalizes_text_and_status(self) -> None:
        request = _request()
        response = object()

        with patch.object(
            translation_routes.templates,
            "TemplateResponse",
            return_value=response,
        ) as template:
            rendered = translation_routes._render_translator_action(
                request,
                " ready ",
                "success",
                status_code=202,
            )

        self.assertIs(rendered, response)
        self.assertEqual(template.call_args.args[2]["message"], "ready")
        self.assertEqual(template.call_args.args[2]["message_kind"], "success")
        self.assertEqual(template.call_args.kwargs["status_code"], 202)

    def test_active_language_prefers_selected_target_then_profile_fallback(self) -> None:
        request = _request()
        selected = SimpleNamespace(profile_id="selected")
        dependencies = SimpleNamespace(
            web_config=SimpleNamespace(),
            profiles=object(),
            bot_config=object(),
        )

        with (
            patch.object(translation_routes, "web_user_id", return_value=7),
            patch.object(translation_routes, "selected_profile_id", return_value="selected"),
            patch.object(translation_routes, "available_profiles", return_value=[selected]),
            patch.object(translation_routes, "target_language", return_value="ja"),
        ):
            selected_language = translation_routes._active_translation_language(
                request,
                dependencies,
            )

        with (
            patch.object(translation_routes, "web_user_id", return_value=7),
            patch.object(translation_routes, "selected_profile_id", return_value="missing"),
            patch.object(translation_routes, "available_profiles", return_value=[selected]),
            patch.object(translation_routes, "default_study_profile", return_value=object()),
            patch.object(translation_routes, "active_profile", return_value=object()),
            patch.object(translation_routes, "effective_profile_language", return_value="zh"),
        ):
            fallback_language = translation_routes._active_translation_language(
                request,
                dependencies,
            )

        self.assertEqual(selected_language, "ja")
        self.assertEqual(fallback_language, "zh")

    def test_preview_media_uses_injected_repository_and_rejects_missing_files(self) -> None:
        repository = WebMediaTokenRepository()
        dependencies = SimpleNamespace(media_tokens=repository)
        request = _request()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preview.mp3"
            path.write_bytes(b"audio")
            token = repository.register_preview(path)
            with patch.object(
                translation_routes,
                "web_dependencies",
                return_value=dependencies,
            ):
                response = translation_routes.preview_media(request, token)

        self.assertEqual(Path(response.path).name, "preview.mp3")

        missing_token = repository.register_preview(Path("/missing/preview.mp3"))
        with (
            patch.object(translation_routes, "web_dependencies", return_value=dependencies),
            self.assertRaises(HTTPException) as raised,
        ):
            translation_routes.preview_media(request, missing_token)
        self.assertEqual(raised.exception.status_code, 404)

    def test_direction_labels_cover_known_and_custom_directions(self) -> None:
        self.assertEqual(
            translation_routes._direction_label(SimpleNamespace(source_language=language_info("en"), target_language=language_info("ja"))),
            "English to Japanese",
        )
        self.assertEqual(
            translation_routes._direction_label(SimpleNamespace(source_language=language_info("en"), target_language=spanish_translation_language().info)),
            "English to Spanish",
        )


def _request():
    return SimpleNamespace(
        state=SimpleNamespace(web_user_id="7", web_csrf_token="csrf-token"),
        cookies={},
    )


def _dependencies(**overrides):
    values = {
        "application_container": _ApplicationContainer(Mock()),
        "media_tokens": WebMediaTokenRepository(),
        "web_config": SimpleNamespace(),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class _ApplicationContainer:
    def __init__(self, workflow: Mock) -> None:
        self.workflow = workflow

    def get(self, dependency):
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is TranslationWorkflow:
            return self.workflow
        raise AssertionError(dependency)


class _WorkflowScope:
    def __init__(self, dependencies: dict[type, object]) -> None:
        self.dependencies = dependencies

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def get(self, dependency):
        return self.dependencies[dependency]


if __name__ == "__main__":
    unittest.main()
