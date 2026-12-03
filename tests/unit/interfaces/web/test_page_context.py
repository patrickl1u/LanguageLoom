"""Tests for shared server-rendered web page context."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

from anki_builder_app.interfaces.web.page_context import (
    acting_user_context,
    admin_page_context,
    available_profiles,
    language_label,
    page_context,
    profile_available_to_user,
    study_target_options,
    target_language,
    translation_language_options,
    user_display_name,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import AnkiRuntime
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)


class PageContextTests(unittest.TestCase):
    def test_admin_context_excludes_disabled_runtimes_from_supplied_inventory(self) -> None:
        enabled = AnkiRuntime("enabled", "Enabled", "http://enabled:8765", True, "", "")
        disabled = AnkiRuntime("disabled", "Disabled", "http://disabled:8765", False, "", "")
        request = SimpleNamespace(
            state=SimpleNamespace(web_selected_user_id="", web_csrf_token="token")
        )
        dependencies = SimpleNamespace(
            app_config=SimpleNamespace(environment=SimpleNamespace(name="test"))
        )

        context = admin_page_context(
            request, dependencies, runtime_inventory=(enabled, disabled)
        )

        self.assertEqual(context["anki_runtimes"], [enabled])

    def test_study_target_options_include_operational_metadata(self) -> None:
        first = _target("one", "Shared", "Chinese", language="zh")
        second = _target("two", "Shared", "Japanese", language="ja")
        second.model_name = "Japanese Note"
        second.is_default = True

        options = study_target_options([first, second])

        self.assertEqual(options[0]["label"], "Chinese | Chinese | Shared | Note")
        self.assertEqual(
            options[1]["label"],
            "Japanese | Japanese | Shared | Japanese Note | Default",
        )
        self.assertEqual(options[1]["language_pack_id"], "japanese")
        self.assertEqual(options[1]["target_language"], "ja")
        self.assertEqual(options[1]["model_name"], "Japanese Note")
        self.assertIs(options[1]["is_default"], True)

    def test_language_options_include_defaults_and_normalize_stale_metadata(self) -> None:
        stale = SimpleNamespace(
            target_language="invalid",
            language_pack_id="japanese",
        )

        options = translation_language_options(
            [stale],
            default_study_target_defaults(),
        )

        self.assertEqual(options, [("zh", "Chinese"), ("ja", "Japanese")])
        self.assertEqual(language_label("zh"), "Chinese")
        self.assertEqual(language_label("xx"), "xx")
        self.assertEqual(target_language(stale), "ja")
        self.assertEqual(target_language(object()), "zh")

    def test_available_profiles_adds_configured_default_and_filters_owners(self) -> None:
        owned = _profile("owned", owner_user_id=7)
        other = _profile("other", owner_user_id=8)
        repository = FakeProfileRepository([owned, other])

        profiles = available_profiles(repository, 7, _bot_config())

        self.assertEqual(
            [profile.profile_id for profile in profiles],
            ["default-chinese", "owned"],
        )

    def test_available_profiles_preserves_shared_default_and_checks_ownership(self) -> None:
        shared = _profile("default-chinese", owner_user_id=None)
        owned = _profile("owned", owner_user_id=7)
        other = _profile("other", owner_user_id=8)

        profiles = available_profiles(
            FakeProfileRepository([shared, owned, other]),
            7,
            _bot_config(),
        )

        self.assertEqual(profiles, [shared, owned])
        self.assertTrue(profile_available_to_user(shared, 7))
        self.assertTrue(profile_available_to_user(owned, 7))
        self.assertFalse(profile_available_to_user(other, 7))

    def test_page_context_uses_typed_dependencies_and_server_session_state(self) -> None:
        owned = _profile("owned", owner_user_id=7)
        repository = FakeProfileRepository([owned], selected=owned)
        configured_defaults = LanguageProfileDefaults(
            language_pack_id="configured-chinese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="zh",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Chinese",
        )
        target_defaults = StudyTargetDefaults(
            {"configured-chinese": configured_defaults}
        )
        request = SimpleNamespace(
            state=SimpleNamespace(
                web_user_id="7",
                web_selected_user_id="",
                web_csrf_token="token",
            ),
            cookies={},
        )
        dependencies = SimpleNamespace(
            app_config=SimpleNamespace(
                environment=SimpleNamespace(name="staging"),
            ),
            web_config=SimpleNamespace(
                profile_cookie_name="profile",
                default_profile_language_pack_id="configured-chinese",
            ),
            bot_config=_bot_config(),
            target_defaults=target_defaults,
            profiles=repository,
            runtimes=SimpleNamespace(list_runtimes=lambda: []),
        )

        context = page_context(request, dependencies, message="ready")

        self.assertEqual(context["web_user_id"], 7)
        self.assertEqual(context["runtime_environment"], "staging")
        self.assertEqual(context["selected_target_id"], "owned")
        self.assertEqual(
            context["language_defaults"],
            target_defaults.by_language_pack_id,
        )
        self.assertIs(
            context["web_profile_form_defaults"],
            configured_defaults,
        )
        self.assertEqual(
            context["translation_language_options"],
            [("zh", "Configured Chinese")],
        )
        self.assertEqual(context["web_csrf_token"], "token")
        self.assertEqual(context["message"], "ready")
        self.assertNotIn("app", vars(request))

        corrected = page_context(
            request,
            dependencies,
            selected_target_id="not-owned",
        )
        self.assertEqual(corrected["selected_target_id"], "owned")

        requested = _profile("requested", owner_user_id=7)
        repository.profiles.append(requested)
        requested_context = page_context(
            request,
            dependencies,
            selected_target_id="requested",
        )
        self.assertIs(requested_context["active_profile"], requested)

    def test_acting_user_context_uses_canonical_selected_user(self) -> None:
        owned = _profile("owned", owner_user_id=8)
        repository = FakeProfileRepository([owned])
        selected_user = SimpleNamespace(id=80, display_name="Selected User")
        request = SimpleNamespace(
            state=SimpleNamespace(
                web_selected_user_id="8",
                web_selected_app_user_id=80,
                web_session_id="abcdefgh-session",
            ),
            cookies={},
        )
        dependencies = SimpleNamespace(
            profiles=repository,
            bot_config=_bot_config(),
            identities=SimpleNamespace(
                user_by_id=lambda app_user_id: selected_user
            ),
            web_config=SimpleNamespace(session_cookie_name="web-session"),
        )

        context = acting_user_context(request, dependencies)

        self.assertEqual(context["user_id"], 8)
        self.assertEqual(context["display_name"], "Selected User")
        self.assertEqual(context["session_label"], "abcdefgh")

    def test_fallback_language_and_user_display_metadata(self) -> None:
        japanese = SimpleNamespace(language_pack_id="japanese")
        owned = _profile("owned", owner_user_id=7)

        self.assertEqual(target_language(japanese), "ja")
        self.assertEqual(user_display_name(7, [owned]), "Owned")
        self.assertEqual(user_display_name(8, [owned]), "Web User 8")


class FakeProfileRepository:
    def __init__(
        self,
        profiles: list[StudyProfile],
        *,
        selected: StudyProfile | None = None,
    ) -> None:
        self.profiles = profiles
        self.selected = selected

    def list_profiles(self) -> list[StudyProfile]:
        return self.profiles

    def profile_by_id(self, profile_id: str) -> StudyProfile | None:
        return next(
            (profile for profile in self.profiles if profile.profile_id == profile_id),
            None,
        )

    def selected_profile_for_user(self, user_id: int) -> StudyProfile | None:
        del user_id
        return self.selected

    def default_profile(self, fallback: StudyProfile) -> StudyProfile:
        return fallback


def _profile(profile_id: str, *, owner_user_id: int | None) -> StudyProfile:
    return StudyProfile(
        profile_id=profile_id,
        display_name=profile_id.title(),
        anki_runtime_id="primary",
        deck_name=profile_id.title(),
        model_name="Model",
        owner_user_id=owner_user_id,
    )


def _target(
    profile_id: str,
    deck_name: str,
    display_name: str,
    *,
    language: str,
):
    return SimpleNamespace(
        profile_id=profile_id,
        deck_name=deck_name,
        display_name=display_name,
        target_language=language,
        language_pack_id="japanese" if language == "ja" else "chinese",
        model_name="Note",
        is_default=False,
    )


def _bot_config():
    return SimpleNamespace(
        anki_runtime_id="primary",
        anki_connect_url="http://anki:8765",
        anki_deck_name="Chinese",
        anki_model_name="Chinese Model",
        anki_lookup_deck_name="Chinese",
    )


if __name__ == "__main__":
    unittest.main()
