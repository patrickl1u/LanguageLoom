"""Tests for deck browsing routes and target selection."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.deck_content.workflows.browse_notes import (
    BrowseNote,
    BrowseNoteSort,
    BrowseNotesPage,
    BrowseNotesQuery,
    BrowseNotesWorkflow,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.web import browse_routes
from anki_builder_app.interfaces.web.media_tokens import WebMediaTokenRepository
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository


class BrowseRouteTests(unittest.TestCase):
    def test_router_owns_complete_browse_surface(self) -> None:
        self.assertEqual(
            [route.path for route in browse_routes.router.routes],
            ["/browse"],
        )

    def test_page_resolves_dependencies_once_and_renders_owned_context(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace()
        response = object()

        with (
            patch.object(browse_routes, "web_dependencies", return_value=dependencies) as resolve,
            patch.object(
                browse_routes,
                "_browse_context",
                return_value={"deck_browser": {}},
            ) as context,
            patch.object(
                browse_routes.templates,
                "TemplateResponse",
                return_value=response,
            ) as template,
        ):
            rendered = browse_routes.browse_page(
                request,
                deck="Deck",
                study_target="target",
                q="term",
                sort="label-asc",
                page=2,
                page_size=10,
                error="offline",
            )

        self.assertIs(rendered, response)
        resolve.assert_called_once_with(request)
        context.assert_called_once_with(
            request,
            dependencies,
            selected_deck="Deck",
            selected_target_id="target",
            search="term",
            sort="label-asc",
            page=2,
            page_size=10,
            error="offline",
        )
        self.assertEqual(template.call_args.args[1], "browse.html")

    def test_deck_helpers_filter_totals_and_choose_requested_profile_or_first(self) -> None:
        names = ["Deck A", "Deck B", "Deck C"]
        stats = [
            {"name": "Deck A", "total_in_deck": 3},
            {"name": "Deck B", "total_in_deck": "bad"},
            "invalid",
        ]

        self.assertEqual(browse_routes._non_empty_deck_names(names, stats), ["Deck A"])
        self.assertEqual(
            browse_routes._non_empty_deck_names(
                names,
                stats,
                required_deck="Deck B",
            ),
            ["Deck A", "Deck B"],
        )
        self.assertEqual(browse_routes._non_empty_deck_names(names, []), names)
        self.assertEqual(browse_routes._deck_total({"total_in_deck": None}), 0)
        self.assertEqual(
            browse_routes._selected_browse_deck("Deck B", "Deck A", names),
            "Deck B",
        )
        self.assertEqual(
            browse_routes._selected_browse_deck("missing", "Deck A", names),
            "Deck A",
        )
        self.assertEqual(browse_routes._selected_browse_deck("", "", names), "Deck A")
        self.assertEqual(browse_routes._selected_browse_deck("", "", []), "")

    def test_browse_context_keeps_resolved_target_authoritative(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace()

        with (
            patch.object(
                browse_routes,
                "_deck_browser",
                return_value={"selected_target_id": "resolved"},
            ),
            patch.object(
                browse_routes,
                "page_context",
                return_value={"selected_target_id": "resolved", "navigation": True},
            ) as page_context,
        ):
            context = browse_routes._browse_context(
                request,
                dependencies,
                selected_deck="Deck",
                selected_target_id="requested",
                error="offline",
            )

        page_context.assert_called_once_with(
            request,
            dependencies,
            selected_target_id="resolved",
        )
        self.assertEqual(context["selected_target_id"], "resolved")
        self.assertEqual(context["error"], "offline")

    def test_deck_browser_projects_repository_data_and_contains_failures(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace(media_tokens=WebMediaTokenRepository())
        profile = SimpleNamespace(profile_id="target", deck_name="Deck")
        repository = Mock()
        repository.deck_names.return_value = ["Deck", "Empty"]
        repository.deck_stats.side_effect = [
            [
                {"name": "Deck", "total_in_deck": 2},
                {"name": "Empty", "total_in_deck": 0},
            ],
            [{"name": "Deck", "total_in_deck": 2}],
        ]
        repository.model_names.return_value = ["Model"]
        page = BrowseNotesPage(
            items=(),
            total_items=1,
            page=1,
            page_size=25,
            total_pages=1,
            first_item=1,
            last_item=1,
            has_previous=False,
            has_next=False,
        )
        workflow = Mock()
        workflow.browse.return_value = page
        scope = _Scope(
            {
                AnkiNoteRepository: repository,
                BrowseNotesWorkflow: workflow,
            }
        )

        with (
            patch.object(
                browse_routes,
                "_target_profile_for_deck",
                return_value=profile,
            ),
            patch.object(browse_routes, "workflow_scope", return_value=scope),
            patch.object(
                browse_routes,
                "_browse_note_rows",
                return_value=[{"note_id": 42}],
            ),
        ):
            result = browse_routes._deck_browser(
                request,
                dependencies,
                selected_deck="Deck",
            )

        self.assertEqual(result["deck_names"], ["Deck"])
        self.assertEqual(result["model_names"], ["Model"])
        self.assertEqual(result["notes"], [{"note_id": 42}])
        self.assertEqual(result["error"], "")
        workflow.browse.assert_called_once_with(
            "Deck",
            BrowseNotesQuery(),
        )

        repository.deck_names.side_effect = RuntimeError("offline")
        repository.deck_stats.side_effect = None
        with (
            patch.object(
                browse_routes,
                "_target_profile_for_deck",
                return_value=profile,
            ),
            patch.object(browse_routes, "workflow_scope", return_value=scope),
        ):
            failed = browse_routes._deck_browser(request, dependencies)

        self.assertEqual(failed["selected_target_id"], "target")
        self.assertEqual(failed["notes"], [])
        self.assertEqual(failed["error"], "offline")

    def test_deck_browser_keeps_target_deck_when_scheduler_stats_are_stale(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace(media_tokens=WebMediaTokenRepository())
        profile = SimpleNamespace(
            profile_id="second-user-ja",
            deck_name="Japanese Test::Second User",
        )
        repository = Mock()
        repository.deck_names.return_value = [
            "Default",
            "Japanese Test::Second User",
        ]
        repository.deck_stats.side_effect = [
            [
                {
                    "name": "Default",
                    "total_in_deck": 0,
                },
                {
                    "name": "Japanese Test::Second User",
                    "total_in_deck": 0,
                },
            ],
            [
                {
                    "name": "Japanese Test::Second User",
                    "total_in_deck": 0,
                }
            ],
        ]
        repository.model_names.return_value = ["Japanese JSON Vocab"]
        page = BrowseNotesPage(
            items=(),
            total_items=1,
            page=1,
            page_size=25,
            total_pages=1,
            first_item=1,
            last_item=1,
            has_previous=False,
            has_next=False,
        )
        workflow = Mock()
        workflow.browse.return_value = page
        scope = _Scope(
            {
                AnkiNoteRepository: repository,
                BrowseNotesWorkflow: workflow,
            }
        )

        with (
            patch.object(
                browse_routes,
                "_target_profile_for_deck",
                return_value=profile,
            ),
            patch.object(browse_routes, "workflow_scope", return_value=scope),
            patch.object(
                browse_routes,
                "_browse_note_rows",
                return_value=[{"note_id": 1784947717851}],
            ),
        ):
            result = browse_routes._deck_browser(request, dependencies)

        self.assertEqual(
            result["deck_names"],
            ["Japanese Test::Second User"],
        )
        self.assertEqual(
            result["selected_deck"],
            "Japanese Test::Second User",
        )
        self.assertEqual(result["notes"], [{"note_id": 1784947717851}])
        workflow.browse.assert_called_once_with(
            "Japanese Test::Second User",
            BrowseNotesQuery(),
        )

    def test_browse_rows_render_audio_and_deck_aware_edit_urls(self) -> None:
        template = SimpleNamespace(
            word_audio_field="Audio",
            sentence_audio_field=None,
        )
        workflow = SimpleNamespace(
            card_template=template,
        )
        state = NoteEditState(
            note_id=42,
            note_key="key",
            revision="test-revision",
            fields={"Audio": "[sound:word.mp3]"},
            display_label="Term",
        )
        page = BrowseNotesPage(
            items=(BrowseNote(state, "Term", "definition", "example"),),
            total_items=1,
            page=1,
            page_size=25,
            total_pages=1,
            first_item=1,
            last_item=1,
            has_previous=False,
            has_next=False,
        )
        dependencies = SimpleNamespace(media_tokens=WebMediaTokenRepository())

        rows = browse_routes._browse_note_rows(
            page,
            workflow,
            "target",
            "Deck & Child",
            dependencies,
        )

        self.assertEqual(rows[0]["note_id"], 42)
        self.assertEqual(rows[0]["definition"], "definition")
        self.assertEqual(rows[0]["audio_previews"][0]["filename"], "word.mp3")
        self.assertEqual(
            rows[0]["edit_url"],
            "/notes/42?study_target=target&deck=Deck+%26+Child",
        )

    def test_pagination_paths_preserve_filter_sort_target_and_page_size(self) -> None:
        page = BrowseNotesPage(
            items=(),
            total_items=30,
            page=2,
            page_size=10,
            total_pages=3,
            first_item=11,
            last_item=20,
            has_previous=True,
            has_next=True,
        )
        query = BrowseNotesQuery(
            search="term & reading",
            sort=BrowseNoteSort.LABEL_DESC,
            page=2,
            page_size=10,
        )

        pagination = browse_routes._pagination_context(
            page,
            deck_name="Deck",
            profile_id="target",
            query=query,
        )

        self.assertIn("study_target=target", pagination["previous_url"])
        self.assertIn("q=term+%26+reading", pagination["previous_url"])
        self.assertIn("sort=label-desc", pagination["next_url"])
        self.assertIn("page=3", pagination["next_url"])

    def test_deck_target_scores_match_exact_lookup_and_family_decks(self) -> None:
        first = _target("one", "Shared", lookup="Lookup")

        self.assertEqual(browse_routes._deck_target_score(first, "Shared", "one"), 105)
        self.assertEqual(browse_routes._deck_target_score(first, "Lookup", "other"), 95)
        self.assertEqual(
            browse_routes._deck_target_score(first, "Shared::Child", "other"),
            70,
        )
        self.assertEqual(
            browse_routes._deck_target_score(first, "Lookup::Child", "other"),
            65,
        )
        self.assertEqual(browse_routes._deck_target_score(first, "Other", "one"), 0)
        self.assertTrue(browse_routes._same_deck_family("Shared::One", "Shared::Two"))
        self.assertFalse(browse_routes._same_deck_family("", "Shared"))

    def test_target_selection_resolves_explicit_and_best_matching_profiles(self) -> None:
        request = SimpleNamespace()
        exact = _target("exact", "Deck")
        active = _target("active", "Other")
        dependencies = SimpleNamespace(
            web_config=object(),
            profiles=object(),
            bot_config=object(),
        )

        with patch.object(
            browse_routes,
            "resolve_target_profile",
            side_effect=lambda request, dependencies, profile_id="": SimpleNamespace(
                profile_id=profile_id or "fallback"
            ),
        ) as resolve:
            explicit = browse_routes._target_profile_for_deck(
                request,
                dependencies,
                "",
                "explicit",
            )

        with (
            patch.object(browse_routes, "web_user_id", return_value=7),
            patch.object(browse_routes, "available_profiles", return_value=[active, exact]),
            patch.object(browse_routes, "default_study_profile", return_value=object()),
            patch.object(browse_routes, "active_profile", return_value=active),
            patch.object(
                browse_routes,
                "resolve_target_profile",
                side_effect=lambda request, dependencies, profile_id="": SimpleNamespace(
                    profile_id=profile_id or "fallback"
                ),
            ),
        ):
            matched = browse_routes._target_profile_for_deck(
                request,
                dependencies,
                "Deck",
            )

        self.assertEqual(explicit.profile_id, "explicit")
        self.assertEqual(matched.profile_id, "exact")
        resolve.assert_called_once_with(request, dependencies, "explicit")

        with patch.object(
            browse_routes,
            "resolve_target_profile",
            return_value=SimpleNamespace(profile_id="fallback"),
        ) as fallback_resolve:
            fallback = browse_routes._target_profile_for_deck(
                request,
                dependencies,
            )

        self.assertEqual(fallback.profile_id, "fallback")
        fallback_resolve.assert_called_once_with(request, dependencies)

        with (
            patch.object(browse_routes, "web_user_id", return_value=7),
            patch.object(browse_routes, "available_profiles", return_value=[active]),
            patch.object(browse_routes, "default_study_profile", return_value=object()),
            patch.object(browse_routes, "active_profile", return_value=active),
            patch.object(
                browse_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="unmatched"),
            ) as unmatched_resolve,
        ):
            unmatched = browse_routes._target_profile_for_deck(
                request,
                dependencies,
                "Unrelated",
            )

        self.assertEqual(unmatched.profile_id, "unmatched")
        unmatched_resolve.assert_called_once_with(request, dependencies)


def _target(profile_id: str, deck_name: str, *, lookup: str = ""):
    return SimpleNamespace(
        profile_id=profile_id,
        deck_name=deck_name,
        lookup_deck_name=lookup,
    )


class _Scope:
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
