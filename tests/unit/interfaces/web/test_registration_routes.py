"""Tests for the Anki registration feature router."""

from __future__ import annotations

from contextlib import contextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from anki_builder_app.interfaces.web import registration_routes
from anki_builder_app.interfaces.vnc_proxy import same_origin
from anki_builder_app.registration.cookies import encode_vnc_cookie
from anki_builder_app.registration.models import RegistrationSession
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)


class RegistrationRouteTests(unittest.TestCase):
    def test_router_owns_complete_registration_surface(self) -> None:
        paths = [route.path for route in registration_routes.router.routes]

        self.assertEqual(
            paths,
            [
                "/admin/anki-registration",
                "/admin/anki-registration/status",
                "/admin/anki-registration/start",
                "/admin/anki-registration/accept",
                "/admin/anki-registration/finish",
                "/admin/anki-registration/cancel",
                "/admin/anki-registration/reset",
                "/admin/anki-registration/instances/{instance_id}/recover",
                "/admin/anki-registration/vnc",
            ],
        )

    def test_registration_profile_uses_defaults_and_reuses_language_target(self) -> None:
        repository = FakeProfileRepository()
        configured_defaults = LanguageProfileDefaults(
            language_pack_id="configured-japanese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="ja",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Japanese",
        )
        target_defaults = StudyTargetDefaults(
            {"configured-japanese": configured_defaults}
        )
        created = registration_routes._registration_profile_for_user(
            repository=repository,
            user_id=7,
            selected_language_pack_id="configured-japanese",
            target_defaults=target_defaults,
            display_name="",
            deck_name="",
            model_name="",
            lookup_deck_name=" lookup ",
            profile_id="",
            anki_runtime_id="primary",
        )

        self.assertEqual(created.profile_id, "web-7-configured-japanese")
        self.assertEqual(created.language_pack_id, "configured-japanese")
        self.assertEqual(created.deck_name, "Configured Deck")
        self.assertEqual(created.model_name, "Configured Model")
        self.assertEqual(created.owner_user_id, 7)
        self.assertEqual(created.lookup_deck_name, "lookup")

        repository.by_language["configured-japanese"] = created
        reused = registration_routes._registration_profile_for_user(
            repository=repository,
            user_id=7,
            selected_language_pack_id="configured-japanese",
            target_defaults=target_defaults,
            display_name="New",
            deck_name="Deck",
            model_name="Model",
            lookup_deck_name="",
            profile_id="different",
            anki_runtime_id="primary",
        )

        self.assertEqual(reused.profile_id, created.profile_id)

    def test_same_origin_allows_absent_or_matching_and_rejects_mismatch(self) -> None:
        self.assertTrue(same_origin(SimpleNamespace(headers={})))
        matching = SimpleNamespace(
            headers={"origin": "https://example.test", "host": "example.test"}
        )
        mismatch = SimpleNamespace(
            headers={"origin": "https://evil.test", "host": "example.test"}
        )
        missing_host = SimpleNamespace(
            headers={"origin": "https://example.test"}
        )

        self.assertTrue(same_origin(matching))
        self.assertFalse(same_origin(mismatch))
        self.assertFalse(same_origin(missing_host))

    def test_start_registration_uses_canonical_owner_and_sets_vnc_cookie(self) -> None:
        dependencies = _dependencies()
        dependencies.registration_lifecycle.request_session.return_value = SimpleNamespace(
            started=True,
            session=SimpleNamespace(id="registration-session"),
            token="registration-token",
            unavailable_reason="",
            state="signing_in",
        )
        request = _request()

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = registration_routes.start_registration(request)

        dependencies.registration_lifecycle.request_session.assert_called_once_with(
            app_user_id=70,
            web_session_id="web-session",
            actor_user_id=7,
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("anki_builder_registration_vnc=", response.headers["set-cookie"])
        self.assertIn("HttpOnly", response.headers["set-cookie"])

    def test_start_registration_reports_instance_unavailability(self) -> None:
        dependencies = _dependencies()
        dependencies.registration_lifecycle.request_session.return_value = SimpleNamespace(
            started=False,
            session=None,
            token="",
            unavailable_reason="No instance is available",
            state="failed",
        )

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = registration_routes.start_registration(_request())

        self.assertIn("No+instance+is+available", response.headers["location"])

    def test_accept_and_private_status_use_selected_canonical_user(self) -> None:
        dependencies = _dependencies()
        dependencies.registration_lifecycle.accept_session.return_value = SimpleNamespace(
            started=True, session=SimpleNamespace(id="accepted-session"),
            token="accepted-token", unavailable_reason="", state="signing_in",
        )
        dependencies.registration_lifecycle.registration_status.return_value = SimpleNamespace(
            state="turn_ready", position=0, seconds_remaining=55,
            unavailable_reason="ready",
        )
        with patch.object(registration_routes, "web_dependencies", return_value=dependencies):
            accepted = registration_routes.accept_registration(_request())
            status_response = registration_routes.registration_status(_request())

        self.assertIn("anki_builder_registration_vnc=", accepted.headers["set-cookie"])
        dependencies.registration_lifecycle.accept_session.assert_called_once_with(
            app_user_id=70, web_session_id="web-session", actor_user_id=7,
        )
        payload = json.loads(status_response.body)
        self.assertEqual(payload["state"], "turn_ready")
        self.assertEqual(payload["seconds_remaining"], 55)
        self.assertEqual(status_response.headers["cache-control"], "no-store")

    def test_finish_replay_does_not_export_or_republish(self) -> None:
        dependencies = _dependencies()
        dependencies.registration.validate_session_token.return_value = None
        dependencies.registration.publication_completed.return_value = True
        request = _request(cookies={
            registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                "registration-session", "registration-token",
            ),
        })
        with patch.object(registration_routes, "web_dependencies", return_value=dependencies):
            response = registration_routes.finish_registration(
                request, display_name="Name", language_pack_id="chinese",
                deck_name="Deck", model_name="Model",
            )

        self.assertIn("already+queued", response.headers["location"])
        dependencies.registration.begin_finish_session.assert_not_called()
        dependencies.registration_publication.publish.assert_not_called()
        self.assertEqual(dependencies.anki_gateway_client_factory.contexts, [])

    def test_finish_registration_persists_profile_account_and_queue(self) -> None:
        dependencies = _dependencies()
        dependencies.registration_publication.publish.return_value = SimpleNamespace(
            account=SimpleNamespace(registration_status="syncing"),
            target=SimpleNamespace(target_id="replacement-japanese"),
        )
        session = SimpleNamespace(id="registration-session", app_user_id=70)
        instance = SimpleNamespace(
            id="registration-1",
            anki_connect_url="http://registration:8765",
        )
        dependencies.registration.validate_session_token.return_value = (
            session,
            instance,
        )
        dependencies.registration.begin_finish_session.return_value = True
        client = Mock()
        client.invoke.side_effect = [{"syncKey": "value"}, None]
        dependencies.anki_gateway_client_factory.client = client
        request = _request(
            cookies={
                registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                    "registration-session",
                    "registration-token",
                )
            }
        )

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = registration_routes.finish_registration(
                request,
                display_name="Japanese",
                language_pack_id="japanese",
                deck_name="Japanese::Vocabulary",
                model_name="Japanese Model",
                lookup_deck_name="Japanese",
                profile_id="",
            )

        publication = dependencies.registration_publication.publish.call_args.kwargs
        target = publication["profile"]
        self.assertEqual(target.profile_id, "web-7-japanese")
        self.assertEqual(target.owner_user_id, 7)
        self.assertEqual(publication["app_user_id"], 70)
        self.assertEqual(publication["registration_payload"], {"syncKey": "value"})
        self.assertEqual(publication["registration_session_id"], "registration-session")
        dependencies.profiles.upsert_profile.assert_not_called()
        dependencies.profiles.set_default_profile_for_user_language.assert_not_called()
        dependencies.profiles.select_profile_for_user.assert_not_called()
        dependencies.registration_publication.publish.assert_called_once()
        dependencies.registration.finish_session.assert_not_called()
        dependencies.registration.begin_finish_session.assert_called_once_with(
            session_id="registration-session",
            web_session_id="web-session",
            app_user_id=70,
        )
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["location"].startswith("/profiles?"))
        self.assertIn("Preparing+your+Anki+account", response.headers["location"])
        self.assertTrue(any(
            f"{dependencies.web_config.profile_cookie_name}=replacement-japanese" in cookie
            for cookie in response.headers.getlist("set-cookie")
        ))
        operation = dependencies.anki_gateway_client_factory.contexts[0]
        self.assertEqual(operation.runtime_id, "registration:registration-1")
        self.assertFalse(operation.unload_on_close)

    def test_finish_registration_rejects_recovery_maintenance_winning_publish(
        self,
    ) -> None:
        dependencies = _dependencies()
        session = SimpleNamespace(id="registration-session", app_user_id=70)
        instance = SimpleNamespace(id="registration-1")
        dependencies.registration.validate_session_token.return_value = (
            session,
            instance,
        )
        dependencies.registration.begin_finish_session.return_value = True
        expected_account = SimpleNamespace(
            account_id="account-70",
            app_user_id=70,
            anki_runtime_id="primary",
            anki_profile_name="AnkiBuilderUser-7",
            registration_status="registered",
        )
        dependencies.accounts.account_for_user.return_value = expected_account
        dependencies.registration_publication.publish.side_effect = PermissionError(
            "The registered Anki account changed or entered maintenance before "
            "registration was published."
        )
        dependencies.anki_gateway_client_factory.client.invoke.side_effect = [
            {"syncKey": "value"},
            None,
        ]
        request = _request(
            cookies={
                registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                    "registration-session",
                    "registration-token",
                )
            }
        )

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = registration_routes.finish_registration(
                request,
                display_name="Chinese",
                language_pack_id="chinese",
                deck_name="Chinese",
                model_name="Chinese JSON Vocab+++",
                lookup_deck_name="",
                profile_id="",
            )

        self.assertIn("entered+maintenance", response.headers["location"])
        dependencies.anki_gateway_client_factory.client.invoke.assert_called_once_with(
            "ankiBuilderExportSyncState",
        )
        dependencies.registration_publication.publish.assert_called_once()
        dependencies.registration_lifecycle.recover_failed_finish.assert_called_once_with(
            session,
            actor_user_id=7,
        )

    def test_finish_registration_rejects_missing_and_invalid_tokens(self) -> None:
        dependencies = _dependencies()
        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            missing = registration_routes.finish_registration(
                _request(),
                display_name="User",
                language_pack_id="chinese",
                deck_name="Deck",
                model_name="Model",
            )

            dependencies.registration.validate_session_token.return_value = None
            invalid = registration_routes.finish_registration(
                _request(
                    cookies={
                        registration_routes.REGISTRATION_VNC_COOKIE: (
                            encode_vnc_cookie("session", "token")
                        )
                    }
                ),
                display_name="User",
                language_pack_id="chinese",
                deck_name="Deck",
                model_name="Model",
            )

        self.assertIn("token+is+missing", missing.headers["location"])
        self.assertIn("invalid+or+expired", invalid.headers["location"])

    def test_finish_rejects_lost_claim_and_reports_cleanup_failure(self) -> None:
        dependencies = _dependencies()
        session = SimpleNamespace(id="registration-session", app_user_id=70)
        dependencies.registration.validate_session_token.return_value = (
            session,
            SimpleNamespace(id="registration-1"),
        )
        request = _request(
            cookies={
                registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                    "registration-session",
                    "registration-token",
                )
            }
        )

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            dependencies.registration.begin_finish_session.return_value = False
            lost_claim = registration_routes.finish_registration(
                request,
                display_name="User",
                language_pack_id="chinese",
                deck_name="Deck",
                model_name="Model",
            )

            dependencies.registration.begin_finish_session.return_value = True
            dependencies.anki_gateway_client_factory.client.invoke.side_effect = (
                RuntimeError("offline")
            )
            dependencies.registration_lifecycle.recover_failed_finish.side_effect = (
                RuntimeError("reset unavailable")
            )
            cleanup_failed = registration_routes.finish_registration(
                request,
                display_name="User",
                language_pack_id="chinese",
                deck_name="Deck",
                model_name="Model",
            )

        self.assertIn("invalid+or+expired", lost_claim.headers["location"])
        self.assertIn("cleanup+failed", cleanup_failed.headers["location"])

    def test_cancel_and_reset_scope_changes_to_current_web_session(self) -> None:
        dependencies = _dependencies()
        session = SimpleNamespace(id="registration-session", app_user_id=70)
        instance = SimpleNamespace(
            id="registration-1",
            anki_connect_url="http://registration:8765",
        )
        dependencies.registration.active_session_for_web_session.return_value = (
            session,
            instance,
        )
        client = Mock()
        dependencies.anki_gateway_client_factory.client = client

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            canceled = registration_routes.cancel_registration(_request())
            reset = registration_routes.reset_registration(_request())

        self.assertEqual(canceled.status_code, 303)
        self.assertEqual(reset.status_code, 303)
        self.assertEqual(
            dependencies.registration_lifecycle.cancel_session.call_count,
            2,
        )

    def test_cancel_reports_cleanup_failure(self) -> None:
        dependencies = _dependencies()
        dependencies.registration.active_session_for_web_session.return_value = (
            SimpleNamespace(id="registration-session", app_user_id=70),
            SimpleNamespace(id="registration-1"),
        )
        dependencies.registration_lifecycle.cancel_session.side_effect = RuntimeError(
            "reset unavailable"
        )

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = registration_routes.cancel_registration(_request())

        self.assertIn("Registration+cleanup+failed", response.headers["location"])

    def test_cancel_and_reset_do_not_query_sessions_without_canonical_owner(self) -> None:
        dependencies = _dependencies()
        dependencies.identities.user_for_identity.return_value = None

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            canceled = registration_routes.cancel_registration(_request())
            reset = registration_routes.reset_registration(_request())

        self.assertIn("Registration+session+canceled", canceled.headers["location"])
        self.assertIn("No+active+registration+session", reset.headers["location"])
        dependencies.registration.active_session_for_web_session.assert_not_called()
        dependencies.registration_lifecycle.cancel_session.assert_not_called()

    def test_operator_can_recover_only_a_quarantined_registration_instance(self) -> None:
        dependencies = _dependencies()
        dependencies.registration_lifecycle.recover_instance.side_effect = [
            True,
            False,
            RuntimeError("Anki unavailable"),
        ]
        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            recovered = registration_routes.recover_registration_instance(
                _request(),
                "registration-1",
            )
            not_pending = registration_routes.recover_registration_instance(
                _request(),
                "registration-1",
            )
            failed = registration_routes.recover_registration_instance(
                _request(),
                "registration-1",
            )

        self.assertIn("queued+for+background+reset", recovered.headers["location"])
        self.assertIn("not+awaiting+cleanup", not_pending.headers["location"])
        self.assertIn("recovery+failed", failed.headers["location"])
        dependencies.registration_lifecycle.recover_instance.assert_called_with(
            "registration-1",
            actor_user_id=7,
        )

    def test_registration_context_contains_canonical_session_owners(self) -> None:
        dependencies = _dependencies()
        session = RegistrationSession(
            id="registration-session",
            web_session_id="web-session",
            app_user_id=70,
            instance_id="instance",
            status="active",
            started_at="started",
            last_seen_at="seen",
            ended_at="",
        )
        instance = SimpleNamespace(id="instance")
        dependencies.registration.active_session_for_web_session.return_value = (
            session,
            instance,
        )
        dependencies.registration.active_sessions.return_value = [session]
        dependencies.registration.list_instances.return_value = [instance]

        with patch.object(
            registration_routes,
            "page_context",
            return_value={"base": True},
        ):
            context = registration_routes._registration_context(
                _request(),
                dependencies,
                message="ready",
            )

        self.assertEqual(context["registration_user_id"], 7)
        self.assertEqual(context["active_sessions"][0]["user_id"], 7)
        self.assertEqual(context["message"], "ready")
        self.assertTrue(context["registration_enabled"])
        self.assertEqual(context["vnc_session_timeout_seconds"], 300)


class RegistrationWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_websocket_rejects_cross_origin_before_resolving_services(self) -> None:
        websocket = FakeWebSocket(
            headers={"origin": "https://evil.test", "host": "example.test"}
        )

        await registration_routes.registration_vnc(websocket)

        self.assertEqual(websocket.closed, [1008])
        self.assertFalse(websocket.accepted)

    async def test_websocket_validates_session_and_proxies_to_private_vnc(self) -> None:
        dependencies = _dependencies()
        dependencies.operator_sessions.session_by_id.return_value = SimpleNamespace(
            effective_app_user_id=70
        )
        dependencies.registration.validate_session_token.return_value = (
            SimpleNamespace(id="registration-session"),
            SimpleNamespace(id="instance", vnc_host="vnc", vnc_port=5900),
        )
        websocket = FakeWebSocket(
            headers={"origin": "https://example.test", "host": "example.test"},
            cookies={
                "web-session": "web-session",
                registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                    "registration-session",
                    "registration-token",
                ),
            },
        )

        with (
            patch.object(
                registration_routes,
                "web_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                registration_routes,
                "serve_registration_vnc",
                new=AsyncMock(),
            ) as serve_vnc,
        ):
            await registration_routes.registration_vnc(websocket)

        authorization_check = serve_vnc.await_args.kwargs["authorization_check"]
        serve_vnc.assert_awaited_once_with(
            websocket,
            repository=dependencies.registration,
            lifecycle=dependencies.registration_lifecycle,
            session=dependencies.registration.validate_session_token.return_value[0],
            instance=dependencies.registration.validate_session_token.return_value[1],
            web_session_id="web-session",
            app_user_id=70,
            actor_user_id=7,
            vnc_token="registration-token",
            vnc_connect_timeout_seconds=10.0,
            authorization_check=authorization_check,
        )
        self.assertTrue(authorization_check())
        dependencies.operator_sessions.session_by_id.return_value = None
        self.assertFalse(authorization_check())
        dependencies.operator_sessions.session_by_id.return_value = SimpleNamespace(
            effective_app_user_id=71,
        )
        self.assertFalse(authorization_check())

    async def test_websocket_rejects_invalid_registration_or_missing_actor(self) -> None:
        dependencies = _dependencies()
        dependencies.operator_sessions.session_by_id.return_value = SimpleNamespace(
            effective_app_user_id=70
        )

        def websocket() -> FakeWebSocket:
            return FakeWebSocket(
                headers={"origin": "https://example.test", "host": "example.test"},
                cookies={
                    "web-session": "web-session",
                    registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                        "registration-session",
                        "registration-token",
                    ),
                },
            )

        invalid = websocket()
        missing_actor = websocket()
        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            dependencies.registration.validate_session_token.return_value = None
            await registration_routes.registration_vnc(invalid)

            dependencies.registration.validate_session_token.return_value = (
                SimpleNamespace(id="registration-session"),
                SimpleNamespace(vnc_host="vnc", vnc_port=5900),
            )
            dependencies.identities.identity_for_user.return_value = None
            await registration_routes.registration_vnc(missing_actor)

        self.assertEqual(invalid.closed, [1008])
        self.assertEqual(missing_actor.closed, [1008])

    async def test_websocket_rejects_operator_without_acting_user(self) -> None:
        dependencies = _dependencies()
        dependencies.operator_sessions.session_by_id.return_value = SimpleNamespace(
            effective_app_user_id=None
        )
        websocket = FakeWebSocket(
            headers={"origin": "https://example.test", "host": "example.test"},
            cookies={
                "web-session": "web-session",
                registration_routes.REGISTRATION_VNC_COOKIE: encode_vnc_cookie(
                    "registration-session",
                    "registration-token",
                ),
            },
        )

        with patch.object(
            registration_routes,
            "web_dependencies",
            return_value=dependencies,
        ):
            await registration_routes.registration_vnc(websocket)

        self.assertEqual(websocket.closed, [1008])
        dependencies.registration.validate_session_token.assert_not_called()


class FakeProfileRepository:
    def __init__(self) -> None:
        self.by_language: dict[str, StudyProfile] = {}

    def default_profile_for_user_language(
        self,
        user_id: int,
        language_pack_id: str,
    ) -> StudyProfile | None:
        del user_id
        return self.by_language.get(language_pack_id)


class FakeWebSocket:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        messages: list[dict[str, object]] | None = None,
    ) -> None:
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.messages = list(messages or [])
        self.closed: list[int] = []
        self.accepted = False
        self.sent: list[bytes] = []

    async def close(self, *, code: int) -> None:
        self.closed.append(code)

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> dict[str, object]:
        return self.messages.pop(0)

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)


def _request(*, cookies: dict[str, str] | None = None):
    return SimpleNamespace(
        state=SimpleNamespace(
            web_user_id="7",
            web_session_id="web-session",
        ),
        cookies=cookies or {},
    )


def _dependencies():
    users = Mock()
    users.ensure_user_for_identity.return_value = SimpleNamespace(
        id=70,
        display_name="Discord User 7",
    )
    users.user_for_identity.return_value = SimpleNamespace(id=70)
    users.identity_for_user.return_value = SimpleNamespace(provider_subject="7")
    profiles = Mock()
    profiles.default_profile_for_user_language.return_value = None
    accounts = Mock()
    accounts.account_for_user.return_value = None
    registration_publication = MagicMock()
    registration = Mock()
    registration.session_seconds_remaining.return_value = 300.0
    registration.publication_completed.return_value = False
    lifecycle = Mock()
    lifecycle.registration_status.return_value = SimpleNamespace(
        state="", position=0, seconds_remaining=0, unavailable_reason="",
    )
    return SimpleNamespace(
        web_config=SimpleNamespace(
            session_cookie_name="web-session",
            session_cookie_max_age_seconds=3600,
            profile_cookie_name="profile",
            cookie_secure=False,
        ),
        bot_config=SimpleNamespace(
            anki_runtime_id="primary",
            anki_connect_url="http://runtime:8765",
            anki_connect_timeout_seconds=23.5,
            anki_dry_run=False,
        ),
        anki_gateway_client_factory=_Gateway(),
        identities=users,
        accounts=accounts,
        profiles=profiles,
        sync_queue=Mock(),
        registration_publication=registration_publication,
        registration_config=SimpleNamespace(
            session_ttl_seconds=300,
            vnc_connect_timeout_seconds=10.0,
            status_poll_seconds=5,
        ),
        registration=registration,
        registration_lifecycle=lifecycle,
        operator_sessions=Mock(),
        target_defaults=default_study_target_defaults(),
    )


class _Gateway:
    def __init__(self) -> None:
        self.client = Mock()
        self.contexts = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        yield self.client


if __name__ == "__main__":
    unittest.main()
