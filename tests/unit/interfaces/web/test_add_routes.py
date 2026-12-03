"""Tests for the web add-card routes."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.anki_runtime.errors import (
    AnkiAdmissionTimeoutError,
    AnkiRuntimeUnavailableError,
)
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    pending_mutation,
)
from anki_builder_app.interfaces.web import add_routes


class AddRouteTests(unittest.TestCase):
    def test_router_owns_complete_add_card_surface(self) -> None:
        self.assertEqual(
            [route.path for route in add_routes.router.routes],
            ["/addcards", "/addcards"],
        )

    def test_page_renders_typed_context(self) -> None:
        request = _request()
        dependencies = _dependencies()
        response = object()

        with (
            patch.object(add_routes, "web_dependencies", return_value=dependencies),
            patch.object(add_routes, "page_context", return_value={"page": "add"}) as context,
            patch.object(add_routes.templates, "TemplateResponse", return_value=response) as template,
        ):
            rendered = add_routes.addcards_page(request, message="ready", error="")

        self.assertIs(rendered, response)
        context.assert_called_once_with(
            request,
            dependencies,
            message="ready",
            error="",
            terms="",
            result="",
        )
        self.assertEqual(template.call_args.args[1], "addcards.html")

    def test_submit_uses_profile_scoped_workflow_and_effective_user(self) -> None:
        request = _request()
        dependencies = _dependencies()
        workflow = Mock()
        workflow.upsert.return_value = object()
        scope = _WorkflowScope(workflow)
        response = object()

        with (
            patch.object(add_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                add_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target"),
            ),
            patch.object(add_routes, "workflow_scope", return_value=scope) as workflow_scope,
            patch.object(add_routes, "render_summary", return_value="Added one"),
            patch.object(add_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs) as context,
            patch.object(add_routes.templates, "TemplateResponse", return_value=response),
        ):
            rendered = add_routes.addcards_submit(
                request,
                terms="term",
                study_target="target",
            )

        self.assertIs(rendered, response)
        workflow_scope.assert_called_once_with(
            request,
            dependencies,
            profile_id="target",
            admission_wait_enabled=True,
        )
        workflow.upsert.assert_called_once_with("term", 7, None)
        self.assertEqual(context.call_args.kwargs["selected_target_id"], "target")
        self.assertEqual(context.call_args.kwargs["result"], "Added one")

    def test_submit_renders_validation_failures_without_retrying_old_contracts(self) -> None:
        request = _request()
        dependencies = _dependencies()

        with (
            patch.object(add_routes, "web_dependencies", return_value=dependencies),
            patch.object(add_routes, "resolve_target_profile", side_effect=ValueError("unknown target")),
            patch.object(add_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs),
            patch.object(add_routes.templates, "TemplateResponse") as template,
        ):
            add_routes.addcards_submit(request, terms="term", study_target="missing")

        self.assertEqual(template.call_args.kwargs["status_code"], 400)
        self.assertEqual(
            template.call_args.args[2]["error"],
            "Add failed: The card operation could not finish. "
            "Review the current result before retrying.",
        )

    def test_submit_reports_committed_add_when_sync_is_pending(self) -> None:
        request = _request()
        dependencies = _dependencies()
        workflow = Mock()
        workflow.upsert.return_value = UpsertSummary(
            parsed_terms=["term"],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[],
            mutation=pending_mutation(
                MutationIdentity("web-add"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )
        scope = _WorkflowScope(workflow)

        with (
            patch.object(add_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                add_routes,
                "resolve_target_profile",
                return_value=SimpleNamespace(profile_id="target"),
            ),
            patch.object(add_routes, "workflow_scope", return_value=scope),
            patch.object(
                add_routes,
                "page_context",
                side_effect=lambda *args, **kwargs: kwargs,
            ),
            patch.object(add_routes.templates, "TemplateResponse") as template,
        ):
            add_routes.addcards_submit(request, terms="term", study_target="target")

        context = template.call_args.args[2]
        self.assertIn("Saved locally", context["result"])
        self.assertNotIn("Add failed", context["result"])

    def test_coordination_errors_keep_form_and_distinguish_busy_from_unavailable(self) -> None:
        for error, expected in (
            (AnkiAdmissionTimeoutError("private data"), "waiting limit"),
            (AnkiRuntimeUnavailableError("private data"), "Anki is currently unavailable"),
        ):
            with self.subTest(error=type(error).__name__):
                workflow = Mock()
                workflow.upsert.side_effect = error
                with (
                    patch.object(add_routes, "web_dependencies", return_value=_dependencies()),
                    patch.object(
                        add_routes, "resolve_target_profile",
                        return_value=SimpleNamespace(profile_id="target"),
                    ),
                    patch.object(add_routes, "workflow_scope", return_value=_WorkflowScope(workflow)),
                    patch.object(add_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs),
                    patch.object(add_routes.templates, "TemplateResponse") as template,
                    self.assertLogs(add_routes.LOGGER, "WARNING") as logs,
                ):
                    add_routes.addcards_submit(_request(), terms="retained terms", study_target="target")
                workflow.upsert.assert_called_once_with("retained terms", 7, None)
                context = template.call_args.args[2]
                self.assertEqual(context["terms"], "retained terms")
                self.assertEqual(context["selected_target_id"], "target")
                self.assertIn(expected, context["error"])
                self.assertNotIn("private data", context["error"])
                self.assertNotIn("private data", " ".join(logs.output))

    def test_failed_summary_does_not_offer_another_write_after_commit(self) -> None:
        workflow = Mock()
        with (
            patch.object(add_routes, "web_dependencies", return_value=_dependencies()),
            patch.object(add_routes, "resolve_target_profile", return_value=SimpleNamespace(profile_id="target")),
            patch.object(add_routes, "workflow_scope", return_value=_WorkflowScope(workflow)),
            patch.object(add_routes, "render_summary", side_effect=RuntimeError("private detail")),
            patch.object(add_routes, "page_context", side_effect=lambda *args, **kwargs: kwargs),
            patch.object(add_routes.templates, "TemplateResponse") as template,
        ):
            add_routes.addcards_submit(_request(), terms="term", study_target="target")
        workflow.upsert.assert_called_once()
        context = template.call_args.args[2]
        self.assertTrue(context["retry_disabled"])
        self.assertIn("Cards were saved", context["error"])
        self.assertIn("Do not resubmit", context["error"])


class _WorkflowScope:
    def __init__(self, workflow: Mock) -> None:
        self.workflow = workflow

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def get(self, dependency):
        if dependency is AddCardsWorkflow:
            return self.workflow
        raise AssertionError(dependency)


def _request():
    return SimpleNamespace(state=SimpleNamespace(web_user_id="7"), cookies={})


def _dependencies():
    return SimpleNamespace(web_config=SimpleNamespace())


if __name__ == "__main__":
    unittest.main()
