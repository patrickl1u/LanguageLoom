"""Tests for profile creation, selection, and navigation routes."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from anki_builder_app.interfaces.web import profile_routes
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.defaults import default_study_target_defaults


class ProfileRouteTests(unittest.TestCase):
    def test_router_owns_complete_profile_surface(self) -> None:
        paths = [route.path for route in profile_routes.router.routes]

        self.assertEqual(paths, ["/", "/profiles", "/profiles", "/profiles/select"])
        self.assertEqual(profile_routes.index().headers["location"], "/profiles")

    def test_profiles_page_renders_typed_page_context(self) -> None:
        dependencies = _dependencies()
        request = _request()
        response = object()

        with (
            patch.object(
                profile_routes,
                "web_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                profile_routes,
                "page_context",
                return_value={"profiles": []},
            ) as context,
            patch.object(
                profile_routes.templates,
                "TemplateResponse",
                return_value=response,
            ) as template_response,
        ):
            rendered = profile_routes.profiles_page(
                request,
                message="ready",
                error="",
            )

        self.assertIs(rendered, response)
        context.assert_called_once_with(
            request,
            dependencies,
            message="ready",
            error="",
        )
        self.assertEqual(template_response.call_args.args[1], "profiles.html")

    def test_create_profile_applies_language_defaults_and_selects_target(self) -> None:
        dependencies = _dependencies()

        with patch.object(
            profile_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = profile_routes.create_profile(
                _request(),
                display_name=" Japanese Study ",
                language_pack_id="japanese",
                anki_runtime_id="primary",
                deck_name=" Japanese::Vocabulary ",
                model_name=" Japanese Model ",
                lookup_deck_name=" Japanese ",
                profile_id="",
            )

        profile = dependencies.target_lifecycle.saved
        self.assertEqual(profile.profile_id, "web-7-japanese-study")
        self.assertEqual(profile.display_name, "Japanese Study")
        self.assertEqual(profile.language_pack_id, "japanese")
        self.assertEqual(profile.owner_user_id, 7)
        self.assertEqual(profile.anki_runtime_id, "primary")
        self.assertIn("profile=web-7-japanese-study", response.headers["set-cookie"])

    def test_create_profile_preserves_explicit_identifier_and_uses_empty_defaults(self) -> None:
        dependencies = _dependencies()

        with patch.object(
            profile_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            profile_routes.create_profile(
                _request(),
                display_name="",
                language_pack_id="chinese",
                anki_runtime_id="primary",
                deck_name="",
                model_name="",
                lookup_deck_name="",
                profile_id=" explicit-id ",
            )

        profile = dependencies.target_lifecycle.saved
        self.assertEqual(profile.profile_id, "explicit-id")
        self.assertEqual(profile.display_name, "Chinese")
        self.assertTrue(profile.deck_name)
        self.assertTrue(profile.model_name)

    def test_create_profile_rejects_the_reserved_primary_target(self) -> None:
        dependencies = _dependencies()
        dependencies.target_lifecycle.error = (
            PermissionError("protected primary collection target")
        )

        with patch.object(
            profile_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = profile_routes.create_profile(
                _request(),
                display_name="Collision",
                language_pack_id="chinese",
                anki_runtime_id="primary",
                deck_name="Chinese",
                model_name="Chinese JSON Vocab+++",
                lookup_deck_name="Chinese",
                profile_id="default-chinese",
            )

        self.assertIsNone(dependencies.target_lifecycle.saved)
        self.assertIn(
            "protected+primary+collection+target",
            response.headers["location"],
        )

    def test_select_profile_clears_default_or_selects_explicit_target(self) -> None:
        dependencies = _dependencies()

        with patch.object(
            profile_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            default = profile_routes.select_profile(
                _request(),
                profile_id=" default-chinese ",
            )
            explicit = profile_routes.select_profile(
                _request(),
                profile_id="custom",
            )

        self.assertEqual(dependencies.profiles.cleared, [7])
        self.assertEqual(dependencies.profiles.selected, (7, "custom"))
        self.assertIn("profile=default-chinese", default.headers["set-cookie"])
        self.assertIn("profile=custom", explicit.headers["set-cookie"])


class FakeProfileRepository:
    def __init__(self) -> None:
        self.upserted = None
        self.defaulted: tuple[int, str] | None = None
        self.selected: tuple[int, str] | None = None
        self.cleared: list[int] = []

    def upsert_profile(self, profile) -> None:
        self.upserted = profile

    def set_default_profile_for_user_language(
        self,
        user_id: int,
        profile_id: str,
    ) -> None:
        self.defaulted = (user_id, profile_id)

    def select_profile_for_user(self, user_id: int, profile_id: str) -> None:
        self.selected = (user_id, profile_id)

    def clear_profile_selection_for_user(self, user_id: int) -> None:
        self.cleared.append(user_id)


class FakeTargetLifecycle:
    def __init__(self) -> None:
        self.saved: StudyProfile | None = None
        self.error: Exception | None = None

    def save_owned_target(
        self,
        *,
        discord_user_id: int,
        display_name: str,
        language_pack_id: str,
        deck_name: str,
        lookup_deck_name: str,
        model_name: str,
        target_id: str,
        requested_runtime_id: str,
    ) -> StudyProfile:
        if self.error is not None:
            raise self.error
        defaults = default_study_target_defaults().for_language(language_pack_id)
        self.saved = StudyProfile(
            profile_id=target_id,
            display_name=display_name.strip() or defaults.display_name,
            anki_runtime_id=requested_runtime_id,
            deck_name=deck_name.strip() or defaults.deck_name,
            model_name=model_name.strip() or defaults.model_name,
            lookup_deck_name=lookup_deck_name.strip(),
            source_language=defaults.source_language,
            target_language=defaults.target_language,
            language_pack_id=defaults.language_pack_id,
            card_template_id=defaults.card_template_id,
            owner_user_id=discord_user_id,
        )
        return self.saved


def _request():
    return SimpleNamespace(
        state=SimpleNamespace(
            web_user_id="7",
            web_selected_user_id="7",
        ),
        cookies={},
    )


def _dependencies():
    users = SimpleNamespace(
        runtime_by_id=lambda runtime_id: (
            SimpleNamespace(runtime_id="primary", enabled=True)
            if runtime_id == "primary"
            else None
        )
    )
    return SimpleNamespace(
        profiles=FakeProfileRepository(),
        target_lifecycle=FakeTargetLifecycle(),
        users=users,
        web_config=SimpleNamespace(
            profile_cookie_name="profile",
            session_cookie_max_age_seconds=3600,
            cookie_secure=False,
        ),
    )


if __name__ == "__main__":
    unittest.main()
