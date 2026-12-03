"""Tests for capability-authenticated onboarding routes."""

from __future__ import annotations

from contextlib import contextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from fastapi.params import Form
from fastapi.responses import HTMLResponse
from anki_builder_app.interfaces.onboarding import routes
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)
from anki_builder_app.user_onboarding.models import (
    OnboardingBrowserSession,
    OnboardingRequest,
)
from anki_builder_app.registration.cookies import encode_vnc_cookie


class OnboardingRouteTests(unittest.TestCase):
    def test_claim_route_requires_form_post_for_redemption(self) -> None:
        claim_get = next(
            route
            for route in routes.router.routes
            if route.path == "/claim/{token}"
        )
        claim_post = next(
            route
            for route in routes.router.routes
            if route.path == "/claim"
        )
        token_parameter = claim_post.dependant.body_params[0]

        self.assertEqual(claim_get.methods, {"GET"})
        self.assertEqual(claim_post.methods, {"POST"})
        self.assertEqual(token_parameter.name, "token")
        self.assertIsInstance(token_parameter.field_info, Form)
        self.assertEqual(
            token_parameter.field_info.media_type,
            "application/x-www-form-urlencoded",
        )

    def test_claim_get_requires_explicit_redemption(self) -> None:
        dependencies = _dependencies()
        rendered = HTMLResponse("confirm")
        with (
            patch.object(
                routes,
                "onboarding_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                routes.templates,
                "TemplateResponse",
                return_value=rendered,
            ) as template,
        ):
            response = routes.claim_page(_request(), "fixture")

        self.assertIs(response, rendered)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "strict-origin")
        self.assertEqual(template.call_args.args[1], "claim.html")
        self.assertEqual(
            template.call_args.args[2],
            {"token": "fixture"},
        )
        dependencies.browser_sessions.redeem_claim.assert_not_called()

    def test_claim_confirmation_template_posts_the_capability(self) -> None:
        rendered = routes.templates.get_template("claim.html").render(
            {"token": "fixture"}
        )

        self.assertIn('method="post" action="/claim"', rendered)
        self.assertIn('name="token" value="fixture"', rendered)

    def test_health_and_invalid_claim_are_bounded(self) -> None:
        self.assertEqual(routes.health().body, b'{"status":"ok"}')
        dependencies = _dependencies()
        dependencies.browser_sessions.redeem_claim.side_effect = (
            PermissionError("expired")
        )

        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            response = routes.redeem_claim(_request(), "invalid")

        self.assertIn("invalid+or+expired", response.headers["location"])

    def test_claim_redemption_sets_strict_browser_and_csrf_cookies(self) -> None:
        dependencies = _dependencies()
        dependencies.browser_sessions.redeem_claim.return_value = (
            OnboardingBrowserSession(
                request=_onboarding(),
                cookie_value="70.browser-secret",
                csrf_token="csrf-secret",
                max_age_seconds=3600,
            )
        )

        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            response = routes.redeem_claim(_request(), "fixture")

        self.assertEqual(response.status_code, 303)
        cookies = response.headers.getlist("set-cookie")
        self.assertEqual(len(cookies), 2)
        self.assertTrue(all("HttpOnly" in cookie for cookie in cookies))
        self.assertTrue(all("SameSite=strict" in cookie for cookie in cookies))
        self.assertTrue(all("Secure" in cookie for cookie in cookies))

    def test_language_selection_requires_bound_session_and_csrf(self) -> None:
        dependencies = _dependencies()
        dependencies.browser_sessions.resolve_browser_session.return_value = (
            _onboarding()
        )
        dependencies.browser_sessions.validate_csrf.return_value = True
        request = _request(
            cookies={routes.ONBOARDING_SESSION_COOKIE: "70.browser-secret"}
        )

        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            response = routes.choose_language(
                request,
                csrf_token="csrf-secret",
                language_pack_id="japanese",
                deck_name="Japanese Personal",
            )

        self.assertEqual(response.status_code, 303)
        dependencies.onboarding.select_language.assert_called_once_with(
            app_user_id=70,
            language_pack_id="japanese",
            deck_name="Japanese Personal",
        )

    def test_setup_page_projects_anonymous_and_active_sessions(self) -> None:
        dependencies = _dependencies()
        configured_defaults = LanguageProfileDefaults(
            language_pack_id="configured-japanese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="ja",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Japanese",
        )
        dependencies.target_defaults = StudyTargetDefaults(
            {"configured-japanese": configured_defaults}
        )
        request = _request(
            cookies={
                routes.ONBOARDING_SESSION_COOKIE: "70.browser-secret",
                routes.ONBOARDING_CSRF_COOKIE: "csrf-secret",
            }
        )
        rendered = HTMLResponse("setup")
        with (
            patch.object(
                routes,
                "onboarding_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                routes.templates,
                "TemplateResponse",
                return_value=rendered,
            ) as template,
        ):
            dependencies.browser_sessions.resolve_browser_session.return_value = (
                None
            )
            anonymous = routes.setup_page(request, error="expired")
            onboarding = _onboarding(
                status="configuring",
                selected_language_pack_id="japanese",
                target_id="onboard-7-japanese",
            )
            dependencies.browser_sessions.resolve_browser_session.return_value = (
                onboarding
            )
            active = (
                SimpleNamespace(id="session"),
                SimpleNamespace(id="instance"),
            )
            dependencies.registration.active_session_for_web_session.return_value = (
                active
            )
            target = SimpleNamespace(deck_name="Japanese")
            dependencies.targets.target_by_id.return_value = target
            authenticated = routes.setup_page(request, message="ready")

        self.assertIs(anonymous, rendered)
        self.assertIs(authenticated, rendered)
        self.assertEqual(template.call_args_list[0].kwargs["status_code"], 401)
        context = template.call_args_list[1].args[2]
        self.assertEqual(template.call_args_list[1].kwargs["status_code"], 200)
        self.assertIs(context["onboarding"], onboarding)
        self.assertIs(context["active_session"], active[0])
        self.assertIs(context["active_instance"], active[1])
        self.assertEqual(context["vnc_session_timeout_seconds"], 300)
        self.assertIs(context["target"], target)
        self.assertEqual(context["languages"], (configured_defaults,))

    def test_browser_mutations_reject_missing_session_or_csrf(self) -> None:
        dependencies = _dependencies()
        request = _request()
        dependencies.browser_sessions.resolve_browser_session.return_value = None
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            with self.assertRaises(HTTPException) as missing:
                routes.choose_language(
                    request,
                    csrf_token="csrf",
                    language_pack_id="chinese",
                    deck_name="",
                )
            dependencies.browser_sessions.resolve_browser_session.return_value = (
                _onboarding()
            )
            dependencies.browser_sessions.validate_csrf.return_value = False
            with self.assertRaises(HTTPException) as invalid:
                routes.choose_language(
                    request,
                    csrf_token="csrf",
                    language_pack_id="chinese",
                    deck_name="",
                )

        self.assertEqual(missing.exception.status_code, 403)
        self.assertEqual(invalid.exception.status_code, 403)

    def test_language_selection_reports_repository_failure(self) -> None:
        dependencies = _authorized_dependencies()
        dependencies.onboarding.select_language.side_effect = (
            ValueError("unsupported")
        )
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            response = routes.choose_language(
                _authorized_request(),
                csrf_token="csrf-secret",
                language_pack_id="unknown",
                deck_name="",
            )

        self.assertIn("could+not+be+saved", response.headers["location"])
        self.assertNotIn("unsupported", response.headers["location"])

    def test_registration_start_requires_target_and_handles_capacity(self) -> None:
        dependencies = _authorized_dependencies(onboarding=_onboarding())
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            missing_target = routes.start_registration(
                _authorized_request(),
                csrf_token="csrf-secret",
            )

            dependencies.browser_sessions.resolve_browser_session.return_value = (
                _onboarding(
                    status="configuring",
                    target_id="onboard-7-chinese",
                )
            )
            dependencies.registration_lifecycle.request_session.return_value = SimpleNamespace(
                started=False,
                session=None,
                token="",
                unavailable_reason="busy",
                state="failed",
            )
            busy = routes.start_registration(
                _authorized_request(),
                csrf_token="csrf-secret",
            )

            dependencies.registration_lifecycle.request_session.return_value = SimpleNamespace(
                started=True,
                session=SimpleNamespace(id="registration-session"),
                token="private-token",
                unavailable_reason="",
                state="signing_in",
            )
            started = routes.start_registration(
                _authorized_request(),
                csrf_token="csrf-secret",
            )

        self.assertIn("Select+an+initial+language", missing_target.headers["location"])
        self.assertIn("busy", busy.headers["location"])
        self.assertIn(
            routes.ONBOARDING_VNC_COOKIE,
            started.headers["set-cookie"],
        )

    def test_turn_acceptance_sets_cookie_and_status_is_authenticated_no_store(self) -> None:
        dependencies = _authorized_dependencies(onboarding=_onboarding(
            status="configuring", target_id="onboard-7-chinese",
        ))
        dependencies.registration_lifecycle.accept_session.return_value = SimpleNamespace(
            started=True, session=SimpleNamespace(id="accepted-session"),
            token="accepted-token", unavailable_reason="", state="signing_in",
        )
        dependencies.registration_lifecycle.registration_status.return_value = SimpleNamespace(
            state="waiting", position=2, seconds_remaining=0,
            unavailable_reason="Waiting for a desktop.",
        )
        with patch.object(routes, "onboarding_dependencies", return_value=dependencies):
            accepted = routes.accept_registration(
                _authorized_request(), csrf_token="csrf-secret",
            )
            status_response = routes.setup_status(_authorized_request())
            dependencies.browser_sessions.resolve_browser_session.return_value = None
            with self.assertRaises(HTTPException) as unavailable:
                routes.setup_status(_authorized_request())

        self.assertIn(routes.ONBOARDING_VNC_COOKIE, accepted.headers["set-cookie"])
        payload = json.loads(status_response.body)
        self.assertEqual(payload["state"], "waiting")
        self.assertEqual(payload["position"], 2)
        self.assertEqual(payload["poll_after_seconds"], 5)
        self.assertEqual(status_response.headers["cache-control"], "no-store")
        self.assertEqual(unavailable.exception.status_code, 401)

    def test_finish_replay_returns_committed_result_without_export_or_republish(self) -> None:
        dependencies = _authorized_dependencies(onboarding=_onboarding(
            status="configuring", target_id="onboard-7-chinese",
        ))
        dependencies.registration.validate_session_token.return_value = None
        dependencies.registration.publication_completed.return_value = True
        request = _authorized_request()
        request.cookies[routes.ONBOARDING_VNC_COOKIE] = encode_vnc_cookie(
            "registration-session", "registration-token",
        )
        with patch.object(routes, "onboarding_dependencies", return_value=dependencies):
            response = routes.finish_registration(request, csrf_token="csrf-secret")

        self.assertIn("provisioning+are+queued", response.headers["location"])
        dependencies.registration.begin_finish_session.assert_not_called()
        dependencies.onboarding.complete_registration.assert_not_called()
        self.assertEqual(dependencies.gateway.contexts, [])

    def test_finish_exports_credentials_queues_sync_without_waiting_for_desktop_reset(self) -> None:
        dependencies = _dependencies()
        onboarding = _onboarding(
            status="configuring",
            selected_language_pack_id="japanese",
            target_id="onboard-7-japanese",
        )
        dependencies.browser_sessions.resolve_browser_session.return_value = (
            onboarding
        )
        dependencies.browser_sessions.validate_csrf.return_value = True
        session = SimpleNamespace(id="registration-session")
        instance = SimpleNamespace(id="registration-1")
        dependencies.registration.validate_session_token.return_value = (
            session,
            instance,
        )
        dependencies.registration.begin_finish_session.return_value = True
        client = Mock()
        client.invoke.side_effect = [{"syncKey": "private-key"}, None]
        dependencies.gateway.client = client
        dependencies.onboarding.complete_registration.return_value = (
            SimpleNamespace(account_id="user-70"),
            SimpleNamespace(id="sync-job"),
        )
        request = _request(
            cookies={
                routes.ONBOARDING_SESSION_COOKIE: "70.browser-secret",
                routes.ONBOARDING_VNC_COOKIE: encode_vnc_cookie(
                    "registration-session",
                    "registration-token",
                ),
            }
        )

        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            response = routes.finish_registration(
                request,
                csrf_token="csrf-secret",
            )

        self.assertEqual(response.status_code, 303)
        dependencies.onboarding.complete_registration.assert_called_once_with(
            app_user_id=70,
            registration_payload={"syncKey": "private-key"},
            registration_session_id="registration-session",
        )
        dependencies.registration.finish_session.assert_not_called()
        dependencies.registration.begin_finish_session.assert_called_once_with(
            session_id="registration-session",
            web_session_id="70.browser-secret",
            app_user_id=70,
        )
        self.assertEqual(
            dependencies.gateway.contexts[0].runtime_id,
            "registration:registration-1",
        )
        client.invoke.assert_called_once_with("ankiBuilderExportSyncState")

    def test_finish_rejects_invalid_session_and_incomplete_login(self) -> None:
        dependencies = _authorized_dependencies(
            onboarding=_onboarding(
                status="configuring",
                target_id="onboard-7-japanese",
            )
        )
        request = _authorized_request()
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            invalid = routes.finish_registration(
                request,
                csrf_token="csrf-secret",
            )

            session = SimpleNamespace(id="registration-session")
            instance = SimpleNamespace(id="registration-1")
            dependencies.registration.validate_session_token.return_value = (
                session,
                instance,
            )
            request.cookies[routes.ONBOARDING_VNC_COOKIE] = encode_vnc_cookie(
                "registration-session",
                "registration-token",
            )
            dependencies.gateway.client.invoke.return_value = {}
            incomplete = routes.finish_registration(
                request,
                csrf_token="csrf-secret",
            )

        self.assertIn("invalid+or+expired", invalid.headers["location"])
        self.assertIn("review+the+login", incomplete.headers["location"])
        self.assertNotIn("credentials", incomplete.headers["location"])
        dependencies.onboarding.complete_registration.assert_not_called()
        dependencies.registration_lifecycle.recover_failed_finish.assert_called_once_with(
            session,
            actor_user_id=7,
        )

    def test_finish_rejects_lost_claim_and_reports_cleanup_failure(self) -> None:
        dependencies = _authorized_dependencies(
            onboarding=_onboarding(
                status="configuring",
                target_id="onboard-7-japanese",
            )
        )
        session = SimpleNamespace(id="registration-session")
        instance = SimpleNamespace(id="registration-1")
        dependencies.registration.validate_session_token.return_value = (
            session,
            instance,
        )
        request = _authorized_request()
        request.cookies[routes.ONBOARDING_VNC_COOKIE] = encode_vnc_cookie(
            "registration-session",
            "registration-token",
        )

        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            dependencies.registration.begin_finish_session.return_value = False
            lost_claim = routes.finish_registration(
                request,
                csrf_token="csrf-secret",
            )

            dependencies.registration.begin_finish_session.return_value = True
            dependencies.gateway.client.invoke.side_effect = RuntimeError("offline")
            dependencies.registration_lifecycle.recover_failed_finish.side_effect = (
                RuntimeError("reset unavailable")
            )
            cleanup_failed = routes.finish_registration(
                request,
                csrf_token="csrf-secret",
            )

        self.assertIn("invalid+or+expired", lost_claim.headers["location"])
        self.assertIn("cleanup+needs+attention", cleanup_failed.headers["location"])
        self.assertNotIn("reset+unavailable", cleanup_failed.headers["location"])

    def test_cancel_and_retry_are_session_scoped(self) -> None:
        dependencies = _authorized_dependencies(
            onboarding=_onboarding(status="syncing")
        )
        request = _authorized_request()
        dependencies.registration.active_session_for_web_session.return_value = (
            SimpleNamespace(id="registration-session"),
            SimpleNamespace(id="registration-1"),
        )
        dependencies.onboarding.retry_sync.return_value = SimpleNamespace(
            id="sync-job"
        )
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            canceled = routes.cancel_registration(
                request,
                csrf_token="csrf-secret",
            )
            retried = routes.retry_sync(
                request,
                csrf_token="csrf-secret",
            )
            dependencies.onboarding.retry_sync.side_effect = RuntimeError("busy")
            failed = routes.retry_sync(
                request,
                csrf_token="csrf-secret",
            )

        self.assertIn("canceled", canceled.headers["location"])
        dependencies.registration_lifecycle.cancel_session.assert_called_once_with(
            session=dependencies.registration.active_session_for_web_session.return_value[0],
            web_session_id="70.browser-secret",
            app_user_id=70,
            actor_user_id=7,
        )
        self.assertIn("sync-job", retried.headers["location"])
        self.assertIn("temporarily+unavailable", failed.headers["location"])
        self.assertNotIn("busy", failed.headers["location"])

    def test_cancel_reports_cleanup_failure(self) -> None:
        dependencies = _authorized_dependencies()
        dependencies.registration.active_session_for_web_session.return_value = (
            SimpleNamespace(id="registration-session"),
            SimpleNamespace(id="registration-1"),
        )
        dependencies.registration_lifecycle.cancel_session.side_effect = RuntimeError(
            "reset unavailable"
        )

        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            response = routes.cancel_registration(
                _authorized_request(),
                csrf_token="csrf-secret",
            )

        self.assertIn("temporarily+unavailable", response.headers["location"])
        self.assertNotIn("reset+unavailable", response.headers["location"])

    def test_public_mutations_require_exact_configured_https_origin(self) -> None:
        dependencies = _authorized_dependencies()
        with patch.object(
            routes, "onboarding_dependencies", return_value=dependencies,
        ):
            for headers in (
                {},
                {"origin": "http://anki-setup"},
                {"origin": "https://evil.example"},
                {"origin": "https://anki-setup.evil.example"},
            ):
                with self.subTest(headers=headers):
                    with self.assertRaises(HTTPException) as rejected:
                        routes.choose_language(
                            _authorized_request(headers=headers),
                            csrf_token="csrf-secret",
                            language_pack_id="chinese",
                            deck_name="Chinese",
                        )
                    self.assertEqual(rejected.exception.status_code, 403)

    def test_public_inputs_are_bounded_before_repository_work(self) -> None:
        dependencies = _authorized_dependencies()
        with patch.object(
            routes, "onboarding_dependencies", return_value=dependencies,
        ):
            invalid_claim = routes.redeem_claim(
                _request(headers={"origin": "https://anki-setup"}), "x" * 513,
            )
            invalid_target = routes.choose_language(
                _authorized_request(),
                csrf_token="csrf-secret",
                language_pack_id="x" * 101,
                deck_name="Chinese",
            )

        self.assertIn("invalid+or+expired", invalid_claim.headers["location"])
        self.assertIn("input+is+invalid", invalid_target.headers["location"])
        dependencies.browser_sessions.redeem_claim.assert_not_called()
        dependencies.onboarding.select_language.assert_not_called()


class OnboardingWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_origin_session_and_registration_token_failures(self) -> None:
        dependencies = _dependencies()
        cross_origin = _WebSocket(headers={"origin": "https://evil"})
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            await routes.registration_vnc(cross_origin)
        cross_origin.close.assert_awaited_once_with(code=1008)

        missing = _WebSocket()
        dependencies.browser_sessions.resolve_browser_session.return_value = None
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            await routes.registration_vnc(missing)
        missing.close.assert_awaited_once_with(code=1008)

        invalid = _authorized_websocket()
        dependencies.browser_sessions.resolve_browser_session.return_value = (
            _onboarding()
        )
        dependencies.registration.validate_session_token.return_value = None
        with patch.object(
            routes,
            "onboarding_dependencies",
            return_value=dependencies,
        ):
            await routes.registration_vnc(invalid)
        invalid.close.assert_awaited_once_with(code=1008)

    async def test_valid_session_delegates_shared_vnc_lifecycle(self) -> None:
        dependencies = _dependencies()
        dependencies.browser_sessions.resolve_browser_session.return_value = (
            _onboarding()
        )
        dependencies.registration.validate_session_token.return_value = (
            SimpleNamespace(id="session"),
            SimpleNamespace(id="instance", vnc_host="vnc", vnc_port=5900),
        )
        websocket = _authorized_websocket()
        with (
            patch.object(
                routes,
                "onboarding_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                routes,
                "serve_registration_vnc",
                new=AsyncMock(),
            ) as serve_vnc,
        ):
            await routes.registration_vnc(websocket)

        authorization_check = serve_vnc.await_args.kwargs["authorization_check"]
        serve_vnc.assert_awaited_once_with(
            websocket,
            repository=dependencies.registration,
            lifecycle=dependencies.registration_lifecycle,
            session=dependencies.registration.validate_session_token.return_value[0],
            instance=dependencies.registration.validate_session_token.return_value[1],
            web_session_id="70.browser-secret",
            app_user_id=70,
            actor_user_id=7,
            vnc_token="registration-token",
            vnc_connect_timeout_seconds=10.0,
            authorization_check=authorization_check,
        )
        self.assertTrue(authorization_check())
        dependencies.browser_sessions.resolve_browser_session.return_value = None
        self.assertFalse(authorization_check())
        dependencies.browser_sessions.resolve_browser_session.return_value = _onboarding()
        dependencies.registration.validate_session_token.return_value = (
            SimpleNamespace(id="session"),
            SimpleNamespace(id="instance", vnc_host="replacement", vnc_port=5900),
        )
        self.assertFalse(authorization_check())


class _Gateway:
    def __init__(self) -> None:
        self.client = Mock()
        self.contexts = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        yield self.client


def _dependencies():
    registration = Mock()
    registration.session_seconds_remaining.return_value = 300.0
    registration.publication_completed.return_value = False
    lifecycle = Mock()
    lifecycle.registration_status.return_value = SimpleNamespace(
        state="", position=0, seconds_remaining=0, unavailable_reason="",
    )
    return SimpleNamespace(
        config=SimpleNamespace(
            public_base_url="https://anki-setup",
            browser_session_ttl_seconds=3600,
        ),
        onboarding=Mock(),
        browser_sessions=Mock(),
        registration_config=SimpleNamespace(
            session_ttl_seconds=300,
            vnc_connect_timeout_seconds=10.0,
            status_poll_seconds=5,
        ),
        registration=registration,
        registration_lifecycle=lifecycle,
        target_defaults=default_study_target_defaults(),
        targets=Mock(),
        gateway=_Gateway(),
    )


def _authorized_dependencies(
    *,
    onboarding: OnboardingRequest | None = None,
):
    dependencies = _dependencies()
    dependencies.browser_sessions.resolve_browser_session.return_value = (
        onboarding or _onboarding()
    )
    dependencies.browser_sessions.validate_csrf.return_value = True
    return dependencies


def _request(
    *,
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
):
    return SimpleNamespace(
        cookies=cookies or {},
        headers=(
            {"origin": "https://anki-setup"}
            if headers is None
            else headers
        ),
    )


def _authorized_request(*, headers: dict[str, str] | None = None):
    return _request(
        cookies={
            routes.ONBOARDING_SESSION_COOKIE: "70.browser-secret",
            routes.ONBOARDING_CSRF_COOKIE: "csrf-secret",
        },
        headers=headers,
    )


def _authorized_websocket():
    return _WebSocket(
        headers={"origin": "https://anki-setup"},
        cookies={
            routes.ONBOARDING_SESSION_COOKIE: "70.browser-secret",
            routes.ONBOARDING_VNC_COOKIE: encode_vnc_cookie(
                "registration-session",
                "registration-token",
            ),
        }
    )


class _WebSocket:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> None:
        self.headers = headers or {}
        self.cookies = cookies or {}
        self.close = AsyncMock()
        self.accept = AsyncMock()


def _onboarding(
    *,
    status: str = "approved",
    selected_language_pack_id: str = "",
    target_id: str = "",
) -> OnboardingRequest:
    return OnboardingRequest(
        app_user_id=70,
        discord_user_id=7,
        display_name="Study User",
        status=status,
        selected_language_pack_id=selected_language_pack_id,
        target_id=target_id,
        sync_status="",
        sync_error="",
    )


if __name__ == "__main__":
    unittest.main()
