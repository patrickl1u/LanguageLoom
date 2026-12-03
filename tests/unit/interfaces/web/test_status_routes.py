"""Tests for Anki status and synchronization routes."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.deck_content.workflows.anki_status import AnkiStatusWorkflow
from anki_builder_app.interfaces.web import status_routes


class StatusRouteTests(unittest.TestCase):
    def test_router_owns_complete_status_surface(self) -> None:
        self.assertEqual(
            [route.path for route in status_routes.router.routes],
            ["/status", "/sync"],
        )

    def test_status_page_uses_one_typed_dependency_context(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace()
        workflow = Mock()
        workflow.check_status.return_value = "ready"
        scope = _Scope({AnkiStatusWorkflow: workflow})
        response = object()

        with (
            patch.object(
                status_routes,
                "web_dependencies",
                return_value=dependencies,
            ) as resolve,
            patch.object(status_routes, "workflow_scope", return_value=scope),
            patch.object(
                status_routes,
                "page_context",
                side_effect=lambda *args, **kwargs: kwargs,
            ) as context,
            patch.object(
                status_routes.templates,
                "TemplateResponse",
                return_value=response,
            ) as template,
        ):
            rendered = status_routes.status_page(request, message="ok")

        self.assertIs(rendered, response)
        resolve.assert_called_once_with(request)
        workflow.check_status.assert_called_once_with()
        self.assertEqual(context.call_args.kwargs["status_text"], "ready")
        self.assertEqual(template.call_args.args[1], "status.html")

    def test_status_page_contains_workflow_failures_and_preserves_explicit_error(self) -> None:
        request = SimpleNamespace()
        dependencies = SimpleNamespace()
        workflow = Mock()
        workflow.check_status.side_effect = RuntimeError("Anki offline")
        scope = _Scope({AnkiStatusWorkflow: workflow})

        with (
            patch.object(status_routes, "web_dependencies", return_value=dependencies),
            patch.object(status_routes, "workflow_scope", return_value=scope),
            patch.object(
                status_routes,
                "page_context",
                side_effect=lambda *args, **kwargs: kwargs,
            ) as context,
            patch.object(status_routes.templates, "TemplateResponse"),
        ):
            status_routes.status_page(request)
            status_routes.status_page(request, error="requested error")

        self.assertEqual(context.call_args_list[0].kwargs["error"], "Anki offline")
        self.assertEqual(context.call_args_list[1].kwargs["error"], "requested error")
        self.assertEqual(context.call_args_list[0].kwargs["status_text"], "")

    def test_sync_enqueues_registered_account_for_canonical_profiles(self) -> None:
        request = _request()
        dependencies = _dependencies()
        account = SimpleNamespace(registration_status="registered")
        job = SimpleNamespace(id="job-1")

        with (
            patch.object(status_routes, "web_dependencies", return_value=dependencies),
            patch.object(
                status_routes,
                "account_for_discord_user",
                return_value=account,
            ) as account_lookup,
            patch.object(
                status_routes,
                "enqueue_account_sync",
                return_value=job,
            ) as enqueue,
        ):
            response = status_routes.sync_now(request)

        account_lookup.assert_called_once_with(
            dependencies.identities,
            dependencies.accounts,
            7,
        )
        enqueue.assert_called_once_with(
            dependencies.sync_queue,
            dependencies.profiles,
            account,
        )
        self.assertIn("Queued+Anki+sync+job+job-1", response.headers["location"])

    def test_sync_rejects_missing_and_unregistered_accounts(self) -> None:
        request = _request()
        dependencies = _dependencies()

        for account in (
            None,
            SimpleNamespace(registration_status="pending"),
        ):
            with (
                self.subTest(account=account),
                patch.object(
                    status_routes,
                    "web_dependencies",
                    return_value=dependencies,
                ),
                patch.object(
                    status_routes,
                    "account_for_discord_user",
                    return_value=account,
                ),
                patch.object(status_routes, "enqueue_account_sync") as enqueue,
            ):
                response = status_routes.sync_now(request)

            enqueue.assert_not_called()
            self.assertTrue(response.headers["location"].startswith("/status?"))
            self.assertIn("registration+is+required", response.headers["location"])


class _Scope:
    def __init__(self, dependencies: dict[type, object]) -> None:
        self.dependencies = dependencies

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def get(self, dependency):
        return self.dependencies[dependency]


def _request():
    return SimpleNamespace(
        state=SimpleNamespace(web_user_id="7"),
        cookies={},
    )


def _dependencies():
    return SimpleNamespace(
        web_config=SimpleNamespace(),
        identities=object(),
        accounts=object(),
        sync_queue=object(),
        profiles=object(),
    )


if __name__ == "__main__":
    unittest.main()
