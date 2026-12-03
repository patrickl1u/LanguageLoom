"""Tests for explicit web session profile resolution."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

from pathlib import Path
import tempfile
import unittest

from starlette.requests import Request
from starlette.responses import Response

from anki_builder_app.administration.operator_sessions import OperatorSessionRepository
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.interfaces.web.session import (
    active_profile,
    ensure_web_session_cookie,
    prepare_web_session,
    selected_web_app_user_id,
    set_selected_profile_cookie,
    web_user_id,
)
from anki_builder_app.study_profiles.models import StudyProfile


class WebSessionProfileTests(unittest.TestCase):
    """Verify session profile fallback does not read process configuration."""

    def test_active_profile_returns_supplied_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            fallback = _fallback_profile()

            profile = active_profile(_request(), _web_config(), repository, fallback)

        self.assertIs(profile, fallback)

    def test_active_profile_prefers_stored_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3").profile_repository()
            stored = StudyProfile(
                profile_id="stored-default",
                display_name="Stored",
                anki_runtime_id="primary",
                deck_name="Chinese::Stored",
                model_name="Stored Model",
                is_default=True,
            )
            repository.upsert_profile(stored)

            profile = active_profile(
                _request(),
                _web_config(),
                repository,
                _fallback_profile(),
            )

        self.assertEqual(profile, stored)

    def test_prepare_resolves_acting_user_only_from_server_side_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            selected = users.identities.ensure_user_for_identity("discord", "456", "Selected")
            sessions = OperatorSessionRepository(users.database, users.identities)
            first_request = _request()

            is_new = prepare_web_session(first_request, _web_config(), sessions)
            session_id = first_request.state.web_session_id
            sessions.select_user(
                session_id=session_id,
                selected_app_user_id=selected.id,
            )
            second_request = _request(cookie=f"session={session_id}; user=999")
            prepare_web_session(second_request, _web_config(), sessions)

        self.assertTrue(is_new)
        self.assertEqual(web_user_id(second_request), 456)
        self.assertEqual(selected_web_app_user_id(second_request), selected.id)

    def test_new_session_cookie_is_opaque_and_contains_no_user_cookie(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            sessions = OperatorSessionRepository(users.database, users.identities)
            request = _request()
            response = Response()

            is_new = prepare_web_session(request, _web_config(), sessions)
            stored = sessions.session_by_id(
                request.state.web_session_id,
                max_age_seconds=3600,
            )
            ensure_web_session_cookie(
                request,
                response,
                _web_config(),
                set_session_cookie=is_new,
            )
            set_cookie = response.headers.get("set-cookie", "")
            self.assertTrue(is_new)
            self.assertIn("session=", set_cookie)
            self.assertNotIn("user=", set_cookie)
            self.assertNotEqual(request.state.web_session_id, "123")
            self.assertIsNone(stored.selected_app_user_id)
            self.assertFalse(users.identities.list_users())
            with self.assertRaisesRegex(Exception, "select an acting user"):
                web_user_id(request)

    def test_unrecognized_cookie_session_id_is_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            sessions = OperatorSessionRepository(users.database, users.identities)
            request = _request(cookie="session=client-selected-id")

            is_new = prepare_web_session(request, _web_config(), sessions)

        self.assertTrue(is_new)
        self.assertNotEqual(request.state.web_session_id, "client-selected-id")

    def test_secure_setting_applies_to_session_and_profile_cookies(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            sessions = OperatorSessionRepository(users.database, users.identities)
            request = _request()
            response = Response()
            config = _web_config(cookie_secure=True)

            is_new = prepare_web_session(request, config, sessions)
            ensure_web_session_cookie(request, response, config, set_session_cookie=is_new)
            set_selected_profile_cookie(response, config, "profile-id")

        cookies = response.headers.getlist("set-cookie")
        self.assertEqual(len(cookies), 2)
        self.assertTrue(all("Secure" in cookie for cookie in cookies))
        self.assertTrue(all("HttpOnly" in cookie for cookie in cookies))


def _request(*, cookie: str = "") -> Request:
    headers = [(b"cookie", cookie.encode("ascii"))] if cookie else []
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "headers": headers,
        }
    )
    request.state.web_user_id = "123"
    return request


def _web_config(*, cookie_secure: bool = False) -> WebConfig:
    return WebConfig(
        host="127.0.0.1",
        port=8000,
        session_cookie_name="session",
        profile_cookie_name="profile",
        cookie_secure=cookie_secure,
        session_cookie_max_age_seconds=3600,
        default_profile_language_pack_id="chinese",
        sync_queue_enabled=False,
        sync_queue_poll_interval_seconds=10,
        sync_queue_max_concurrent_runtimes=1,
    )


def _fallback_profile() -> StudyProfile:
    return StudyProfile(
        profile_id="default-chinese",
        display_name="Fallback",
        anki_runtime_id="primary",
        deck_name="Chinese::Fallback",
        model_name="Fallback Model",
        is_default=True,
    )


if __name__ == "__main__":
    unittest.main()
