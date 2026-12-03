"""Tests for web profile ownership and workflow-scope resolution."""

from __future__ import annotations
from tests.helpers.translation import translation_languages
from anki_builder_app.content.translation import TranslationLanguageRegistry

from tests.helpers.canonical_users import canonical_user_adapters

import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.interfaces.web.profile_resolution import (
    language_defaults_for_code,
    resolve_profile_for_language,
    resolve_target_profile,
    resolve_translation_profile,
    workflow_scope,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)


class ProfileResolutionTests(unittest.TestCase):
    def test_target_resolution_uses_canonical_fallback_and_enforces_owner(self) -> None:
        with _repository() as (repository, dependencies):
            owned = _profile("owned", owner_user_id=123)
            other = _profile("other", owner_user_id=456)
            repository.upsert_profile(owned)
            repository.upsert_profile(other)

            fallback = resolve_target_profile(_request(), dependencies)
            selected = resolve_target_profile(_request(), dependencies, "owned")
            with self.assertRaisesRegex(PermissionError, "not available"):
                resolve_target_profile(_request(), dependencies, "other")
            with self.assertRaisesRegex(LookupError, "not found"):
                resolve_target_profile(_request(), dependencies, "missing")

        self.assertEqual(fallback.profile_id, "default-chinese")
        self.assertEqual(selected.profile_id, "owned")

    def test_target_resolution_prefers_canonical_selected_profile(self) -> None:
        with _repository() as (repository, dependencies):
            selected = _profile("selected", owner_user_id=123)
            repository.upsert_profile(selected)
            repository.select_profile_for_user(123, selected.profile_id)

            resolved = resolve_target_profile(_request(), dependencies)

        self.assertEqual(resolved.profile_id, "selected")

    def test_language_resolution_prefers_explicit_active_then_language_default(self) -> None:
        with _repository() as (repository, dependencies):
            default = _profile(
                "ja-default",
                owner_user_id=123,
                language_pack_id="japanese",
                target_language="ja",
            )
            alternate = _profile(
                "ja-alternate",
                owner_user_id=123,
                language_pack_id="japanese",
                target_language="ja",
            )
            repository.upsert_profile(default)
            repository.upsert_profile(alternate)

            explicit = resolve_profile_for_language(
                _request(),
                dependencies,
                "ja",
                alternate.profile_id,
            )
            preferred_default = resolve_profile_for_language(
                _request(),
                dependencies,
                "ja",
            )
            repository.select_profile_for_user(123, alternate.profile_id)
            active = resolve_profile_for_language(
                _request(),
                dependencies,
                "ja",
            )

        self.assertEqual(explicit.profile_id, "ja-alternate")
        self.assertEqual(preferred_default.profile_id, "ja-default")
        self.assertTrue(preferred_default.is_default)
        self.assertEqual(active.profile_id, "ja-alternate")

    def test_language_resolution_requires_explicitly_provisioned_target(self) -> None:
        configured_defaults = LanguageProfileDefaults(
            language_pack_id="configured-japanese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="ja",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Japanese",
        )
        with _repository(
            StudyTargetDefaults(
                {"configured-japanese": configured_defaults}
            )
        ) as (repository, dependencies):
            with self.assertRaisesRegex(
                LookupError,
                "Create the Configured Japanese study target",
            ):
                resolve_profile_for_language(
                    _request(),
                    dependencies,
                    "ja",
                )

            self.assertIsNone(
                repository.profile_by_id("web-123-configured-japanese")
            )

    def test_translation_resolution_honors_target_then_language_then_selection(self) -> None:
        with _repository() as (repository, dependencies):
            japanese = _profile(
                "ja",
                owner_user_id=123,
                language_pack_id="japanese",
                target_language="ja",
            )
            repository.upsert_profile(japanese)

            target = resolve_translation_profile(
                _request(),
                dependencies,
                "ja",
                "zh",
            )
            language = resolve_translation_profile(
                _request(),
                dependencies,
                "",
                "ja",
            )
            fallback = resolve_translation_profile(
                _request(),
                dependencies,
                "",
                "",
            )

        self.assertEqual(target.profile_id, "ja")
        self.assertEqual(language.profile_id, "ja")
        self.assertEqual(fallback.profile_id, "default-chinese")

    def test_workflow_scope_carries_resolved_profile_and_user(self) -> None:
        with _repository() as (_repository_value, dependencies):
            scope = workflow_scope(_request(), dependencies)

        context = dependencies.application_container.context
        self.assertIs(scope, dependencies.application_container.scope)
        self.assertEqual(
            context[DiscordRequestContext],
            DiscordRequestContext(user_id=123, profile_id="default-chinese"),
        )

    def test_language_defaults_validate_supported_codes(self) -> None:
        target_defaults = default_study_target_defaults()
        self.assertEqual(
            language_defaults_for_code(
                "ja",
                target_defaults,
                translation_languages(),
            ).language_pack_id,
            "japanese",
        )
        with self.assertRaises(ValueError):
            language_defaults_for_code("xx", target_defaults, translation_languages())

    def test_add_scope_explicitly_enables_bounded_waiting(self) -> None:
        with _repository() as (_repository_value, dependencies):
            workflow_scope(_request(), dependencies, admission_wait_enabled=True)
        context = dependencies.application_container.context[DiscordRequestContext]
        self.assertTrue(context.admission_wait_enabled)


class FakeApplicationContainer:
    def __init__(self) -> None:
        self.context = None
        self.scope = SimpleNamespace()

    def get(self, dependency):
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        raise LookupError(dependency)

    def __call__(self, context):
        self.context = context
        return self.scope


class _repository:
    def __init__(
        self,
        target_defaults: StudyTargetDefaults | None = None,
    ) -> None:
        self.target_defaults = (
            target_defaults
            if target_defaults is not None
            else default_study_target_defaults()
        )

    def __enter__(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        users = canonical_user_adapters(Path(self.temp_dir.name) / "profiles.sqlite3")
        repository = users.profile_repository()
        application_container = FakeApplicationContainer()
        dependencies = SimpleNamespace(
            profiles=repository,
            web_config=SimpleNamespace(
                profile_cookie_name="profile",
            ),
            bot_config=_bot_config(),
            target_defaults=self.target_defaults,
            application_container=application_container,
        )
        return repository, dependencies

    def __exit__(self, exc_type, exc, traceback) -> None:
        del exc_type, exc, traceback
        self.temp_dir.cleanup()


def _request():
    return SimpleNamespace(
        state=SimpleNamespace(web_user_id="123"),
        cookies={},
    )


def _profile(
    profile_id: str,
    *,
    owner_user_id: int,
    language_pack_id: str = "chinese",
    target_language: str = "zh",
) -> StudyProfile:
    return StudyProfile(
        profile_id=profile_id,
        display_name=profile_id,
        anki_runtime_id="primary",
        deck_name=profile_id,
        model_name="Model",
        language_pack_id=language_pack_id,
        target_language=target_language,
        card_template_id=(
            "japanese-vocab-v1"
            if language_pack_id == "japanese"
            else "chinese-vocab-v1"
        ),
        owner_user_id=owner_user_id,
    )


def _bot_config():
    return SimpleNamespace(
        anki_runtime_id="primary",
        anki_connect_url="http://fallback:8765",
        anki_deck_name="Chinese",
        anki_model_name="Chinese Model",
        anki_lookup_deck_name="Chinese",
    )


if __name__ == "__main__":
    unittest.main()
