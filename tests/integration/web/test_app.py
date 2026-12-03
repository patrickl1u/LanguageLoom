"""HTTP integration tests for the FastAPI web application."""

from __future__ import annotations
from tests.helpers.translation import translation_languages, NoLanguageMatch
from anki_builder_app.content.translation import TranslationLanguageRegistry

from anki_builder_app.content.translation import TranslationReading
from tests.helpers.translation import language_info


import base64
import json
import re
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import Mock, patch

from anki_builder_app.content.translation import LanguageDirectionDetector, TranslationResult, TranslationWorkflow
from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    no_change_mutation,
)
from anki_builder_app.content.translation import TranslationAudioService
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.interfaces.web.app import create_app
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.interfaces.web import add_routes, translation_routes
from anki_builder_app.interfaces.web.dependencies import web_dependencies
from anki_builder_app.administration.operator_sessions import OperatorSessionRepository
from anki_builder_app.user_onboarding.repository import OnboardingRepository
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.registration.models import RegistrationResetTicket
from anki_builder_app.libs.anki_connect.fake_client import FakeAnkiConnectClient
from anki_builder_app.persistence.bootstrap import initialize_runtime_database
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users import AnkiAccount
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)
from tests.helpers.web_server import LiveWebTestClient
from tests.helpers.japanese_translation import TranslationProviderPeer, japanese_translation_workflow

T = TypeVar("T")
TEST_WEB_USER_ID = 111_111_111_111_111_111


class CsrfTestClient(LiveWebTestClient):
    """Submit the current server-side synchronizer token like the browser forms."""

    workflow_container: object | None = None

    def post(self, url: str, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("x-csrf-token", self._csrf_token())
        return super().post(url, headers=headers, **kwargs)

    def _csrf_token(self) -> str:
        config = _service(self, WebConfig)
        cookie_name = config.session_cookie_name
        session_id = self.cookies.get(cookie_name)
        if not session_id:
            super().get("/profiles")
            session_id = self.cookies.get(cookie_name)
        if not session_id:
            raise AssertionError("web session cookie was not created")
        session = _service(self, OperatorSessionRepository).session_by_id(
            session_id,
            max_age_seconds=config.session_cookie_max_age_seconds,
        )
        if session is None:
            raise AssertionError("operator session was not created")
        return session.csrf_token


class WebInterfaceTests(unittest.TestCase):
    """Verify web session, profile, and registration flows."""

    def test_sqlite_session_contention_does_not_block_health_or_public_static(self):
        with _web_client(select_user=False) as client:
            database = _service(client, RuntimeDatabase)
            sessions = _service(client, OperatorSessionRepository)
            entered = Event()
            resolve = sessions.resolve_session
            def observed_resolution(session_id):
                entered.set()
                return resolve(session_id)
            connection = database.connect()
            connection.execute("BEGIN IMMEDIATE")
            with ThreadPoolExecutor(max_workers=2) as workers, patch.object(
                sessions, "resolve_session", side_effect=observed_resolution,
            ):
                try:
                    blocked = workers.submit(client.get, "/profiles")
                    self.assertTrue(entered.wait(3))
                    for path in ("/health", "/ready", "/static/translator.js"):
                        response = workers.submit(client.get, path).result(timeout=2)
                        self.assertEqual(response.status_code, 200)
                        self.assertNotIn("set-cookie", response.headers)
                finally:
                    connection.rollback()
                    connection.close()
                blocked.result(timeout=3)

    def test_session_capacity_failure_is_retryable_without_entering_route(self):
        from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
        with _web_client(select_user=False) as client, patch(
            "anki_builder_app.interfaces.web.app.prepare_web_session",
            side_effect=BlockingWorkBusyError("capacity"),
        ):
            response = client.get("/profiles")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers["retry-after"], "1")
            self.assertNotIn("set-cookie", response.headers)

    def test_health_probes_do_not_open_database_or_create_browser_sessions(self) -> None:
        with _web_client(select_user=False) as client:
            database = _service(client, RuntimeDatabase)
            with patch.object(
                type(database), "connect", side_effect=AssertionError("health probe opened runtime storage"),
            ):
                for path, status in (("/health", "ok"), ("/ready", "ready")):
                    for cookie in ("", "anki_builder_web_session=expired-session"):
                        with self.subTest(path=path, cookie=bool(cookie)):
                            response = client.get(path, headers={"Cookie": cookie}, follow_redirects=False)
                            self.assertEqual(response.status_code, 200)
                            self.assertEqual(response.json(), {"status": status, "service": "anki-builder-web"})
                            self.assertNotIn("set-cookie", response.headers)
                            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(len(client.cookies), 0)

    def test_profiles_page_sets_only_opaque_operator_session_cookie(self) -> None:
        with _web_client() as client:
            response = client.get("/profiles")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("Default Chinese", response.text)
        self.assertIn("<dt>Environment</dt><dd><strong>test</strong></dd>", response.text)
        self.assertIn('href="/translate"', response.text)
        self.assertIn('href="/admin"', response.text)
        self.assertIn('href="/browse"', response.text)
        self.assertIn("anki_builder_web_session", client.cookies)
        self.assertEqual(set(client.cookies), {"anki_builder_web_session"})

    def test_profiles_page_requires_an_explicit_acting_user(self) -> None:
        with _web_client(select_user=False) as client:
            response = client.get("/profiles", follow_redirects=False)

        self.assertEqual(response.status_code, 303)
        self.assertIn("Select+an+acting+user", response.headers["location"])

    def test_admin_page_immediately_renders_new_onboarding_request(self) -> None:
        with _web_client() as client:
            _service(client, OnboardingRepository).request_access(
                discord_user_id=120000000000000005,
                display_name="Example Learner",
            )

            admin = client.get("/admin/users")

        self.assertEqual(admin.status_code, 200)
        self.assertEqual(admin.headers["cache-control"], "no-store")
        self.assertIn("Example Learner", admin.text)
        self.assertIn("120000000000000005", admin.text)
        self.assertIn("requested", admin.text)

    def test_arbitrary_numeric_user_cookie_is_ignored(self) -> None:
        with _web_client() as client:
            client.cookies.set("untrusted_numeric_user", "120000000000000099")
            response = client.get("/profiles")
            admin = client.get("/admin/users")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("120000000000000099", admin.text)
        self.assertIn(str(TEST_WEB_USER_ID), admin.text)

    def test_post_routes_reject_missing_and_forged_csrf_tokens(self) -> None:
        with _web_client() as client:
            page = client.get("/profiles")
            missing = client.request("POST", "/sync")
            forged = client.request(
                "POST",
                "/sync",
                headers={"x-csrf-token": "forged"},
            )

        self.assertIn('name="_csrf_token"', page.text)
        self.assertEqual(missing.status_code, 403)
        self.assertEqual(missing.json()["detail"], "invalid CSRF token")
        self.assertEqual(forged.status_code, 403)
        self.assertEqual(forged.json()["detail"], "invalid CSRF token")

    def test_profile_form_defaults_to_japanese_language_values(self) -> None:
        with _web_client() as client:
            response = client.get("/profiles")

        self.assertEqual(response.status_code, 200)
        self.assertIn('<option value="japanese" selected>Japanese</option>', response.text)
        self.assertIn('name="display_name" value="Japanese"', response.text)
        self.assertIn('name="deck_name" value="Japanese"', response.text)
        self.assertIn('name="model_name" value="Japanese JSON Vocab"', response.text)

    def test_create_japanese_profile_selects_it(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _register_account(
                client,
                discord_user_id=TEST_WEB_USER_ID,
                display_label="Registered Web User",
                sync_state={"syncKey": "test"},
            )
            response = client.post(
                "/profiles",
                data={
                    "display_name": "Japanese Test",
                    "language_pack_id": "japanese",
                    "anki_runtime_id": "primary",
                    "deck_name": "Japanese::Test",
                    "lookup_deck_name": "",
                    "model_name": "Japanese JSON Vocab",
                    "profile_id": "web-test-japanese",
                },
                follow_redirects=False,
            )
            profiles = client.get("/profiles")

        self.assertEqual(response.status_code, 303)
        self.assertIn("web-test-japanese", profiles.text)
        self.assertIn("Japanese::Test", profiles.text)

    def test_registration_finish_creates_account_profiles_and_queue_job(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            start = _start_registration(client)
            self.assertEqual(start.status_code, 303)

            finish = client.post(
                "/admin/anki-registration/finish",
                data={
                    "display_name": "Registered Japanese",
                    "language_pack_id": "japanese",
                    "deck_name": "Japanese::Registered",
                    "lookup_deck_name": "",
                    "model_name": "Japanese JSON Vocab",
                    "profile_id": "registered-ja",
                },
                follow_redirects=False,
            )
            profiles = client.get("/profiles")
            account_repository = _service(client, AnkiAccountRepository)
            accounts = account_repository.list_accounts(registered_only=False)
            ready_accounts = account_repository.list_accounts()
            jobs = _service(client, SqliteAnkiUserSyncQueueRepository).list_jobs()
            stored_profiles = _service(client, StudyProfileRepository).list_profiles()
            desktops = _service(client, RegistrationRepository).list_instances()

        self.assertEqual(finish.status_code, 303)
        self.assertIn("registered-ja", profiles.text)
        self.assertIn("Japanese::Registered", profiles.text)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].display_label, "Registered Japanese")
        self.assertEqual(accounts[0].registration_status, "syncing")
        self.assertEqual(ready_accounts, [])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].app_user_id, accounts[0].app_user_id)
        self.assertEqual(jobs[0].profile_count, 1)
        self.assertEqual(jobs[0].status, "pending")
        self.assertEqual(desktops[0].lifecycle_status, "cleanup_required")
        owned_profile_ids = {
            profile.profile_id
            for profile in stored_profiles
            if profile.owner_user_id == TEST_WEB_USER_ID
        }
        self.assertEqual(owned_profile_ids, {"registered-ja"})

    def test_registration_form_defaults_to_japanese_language_values(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            start = _start_registration(client)
            response = client.get("/admin/anki-registration")

        self.assertEqual(start.status_code, 303)
        self.assertEqual(response.status_code, 200)
        self.assertIn('<option value="japanese" selected>Japanese</option>', response.text)
        self.assertIn('name="display_name" value="Registered Japanese"', response.text)
        self.assertIn('name="deck_name" value="Japanese"', response.text)
        self.assertIn('name="model_name" value="Japanese JSON Vocab"', response.text)

    def test_acting_user_registration_stores_account_under_effective_discord_id(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _upsert_app_user(client, 12345, "Acting User")
            acting_user = client.post(
                "/admin/acting-user",
                data={"user_id": "12345"},
                follow_redirects=False,
            )
            self.assertEqual(acting_user.status_code, 303)
            start = _start_registration(client)
            self.assertEqual(start.status_code, 303)

            finish = client.post(
                "/admin/anki-registration/finish",
                data={
                    "display_name": "Acting User Japanese",
                    "language_pack_id": "japanese",
                    "deck_name": "Japanese::Acting User",
                    "lookup_deck_name": "",
                    "model_name": "Japanese JSON Vocab",
                    "profile_id": "acting-user-ja",
                },
                follow_redirects=False,
            )
            account = _account_for_discord(client, 12345)
            profile = _service(client, StudyProfileRepository).default_profile_for_user_language(
                12345,
                "japanese",
            )
            jobs = _service(client, SqliteAnkiUserSyncQueueRepository).list_jobs()
            session_id = client.cookies.get(_service(client, WebConfig).session_cookie_name)
            events = _service(client, OperatorSessionRepository).events_for_session(session_id)

        self.assertEqual(finish.status_code, 303)
        self.assertIsNotNone(account)
        self.assertIsNotNone(profile)
        self.assertEqual(profile.profile_id, "acting-user-ja")
        self.assertEqual(profile.deck_name, "Japanese::Acting User")
        self.assertEqual(profile.owner_user_id, 12345)
        self.assertEqual(jobs[0].app_user_id, account.app_user_id)
        self.assertEqual([event.action for event in events], ["select", "select"])
        self.assertEqual(events[-1].effective_app_user_id, account.app_user_id)

    def test_registration_reset_clears_active_session(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            start = _start_registration(client)
            reset = client.post("/admin/anki-registration/reset", follow_redirects=False)
            sessions = _service(client, RegistrationRepository).active_sessions()

        self.assertEqual(start.status_code, 303)
        self.assertEqual(reset.status_code, 303)
        self.assertEqual(sessions, ())

    def test_registration_finish_keeps_session_active_when_export_fails(self) -> None:
        original_invoke = FakeAnkiConnectClient.invoke
        export_calls = 0

        def fake_invoke(self, action: str, params: dict | None = None):
            nonlocal export_calls
            if action == "ankiBuilderExportSyncState":
                export_calls += 1
                raise RuntimeError("export boom")
            return original_invoke(self, action, params)

        with patch.object(FakeAnkiConnectClient, "invoke", fake_invoke):
            with _web_client() as client:
                client.get("/profiles")
                _start_registration(client)
                finish = client.post(
                    "/admin/anki-registration/finish",
                    data={
                        "display_name": "Registered Japanese",
                        "language_pack_id": "japanese",
                        "deck_name": "Japanese::Registered",
                        "lookup_deck_name": "",
                        "model_name": "Japanese JSON Vocab",
                        "profile_id": "registered-ja",
                    },
                    follow_redirects=False,
                )
                sessions = _service(client, RegistrationRepository).active_sessions()
                accounts = _service(client, AnkiAccountRepository).list_accounts()

        self.assertEqual(finish.status_code, 303)
        self.assertIn("export+boom", finish.headers["location"])
        self.assertEqual(export_calls, 1)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(len(accounts), 0)

    def test_static_vendor_novnc_asset_is_served(self) -> None:
        with _web_client() as client:
            response = client.get("/static/vendor/novnc/core/rfb.js")

        self.assertEqual(response.status_code, 200)
        self.assertIn("noVNC", response.text)

    def test_shared_vnc_keyboard_controller_is_served(self) -> None:
        with _web_client() as client:
            controller = client.get("/static/vnc_keyboard.js")
            registration = client.get("/static/anki_registration_vnc.js")

        self.assertEqual(controller.status_code, 200)
        self.assertIn("javascript", controller.headers["content-type"])
        self.assertIn("export function mountVncKeyboard", controller.text)
        self.assertIn("keysyms.lookup", controller.text)
        self.assertIn('capture.value = ""', controller.text)
        self.assertEqual(registration.status_code, 200)
        self.assertIn('from "/static/vnc_keyboard.js"', registration.text)
        self.assertIn("rfb.sendKey(keysym, code)", registration.text)

    def test_static_vendor_novnc_pako_dependencies_are_served(self) -> None:
        paths = [
            "/static/vendor/novnc/vendor/pako/lib/zlib/inflate.js",
            "/static/vendor/novnc/vendor/pako/lib/zlib/deflate.js",
            "/static/vendor/novnc/vendor/pako/lib/zlib/zstream.js",
            "/static/vendor/novnc/vendor/pako/lib/utils/common.js",
        ]
        with _web_client() as client:
            responses = {path: client.get(path) for path in paths}

        for path, response in responses.items():
            with self.subTest(path=path):
                self.assertEqual(response.status_code, 200)
                self.assertIn("javascript", response.headers["content-type"])

    def test_base_template_loads_manual_theme_toggle(self) -> None:
        with _web_client() as client:
            response = client.get("/profiles")

        self.assertEqual(response.status_code, 200)
        self.assertIn('<script src="/static/theme.js"></script>', response.text)
        self.assertIn('id="theme-toggle"', response.text)
        self.assertIn('id="theme-toggle-label"', response.text)
        self.assertIn('aria-label="Toggle dark mode"', response.text)

    def test_theme_static_assets_define_dark_mode_behavior(self) -> None:
        with _web_client() as client:
            script = client.get("/static/theme.js")
            stylesheet = client.get("/static/style.css")

        self.assertEqual(script.status_code, 200)
        self.assertIn("anki-builder-theme", script.text)
        self.assertIn("localStorage", script.text)
        self.assertIn("prefers-color-scheme: dark", script.text)
        self.assertIn("aria-pressed", script.text)
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn(':root[data-theme="dark"]', stylesheet.text)
        self.assertIn("--topbar-bg", stylesheet.text)
        self.assertIn(".theme-toggle", stylesheet.text)

    def test_translate_page_is_available(self) -> None:
        with _web_client() as client:
            response = client.get("/translate")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Translate", response.text)
        self.assertIn("translator-thread", response.text)
        self.assertNotIn('name="study_target"', response.text)
        self.assertIn("Language", response.text)
        self.assertIn('<option value="zh"', response.text)
        self.assertIn('<option value="ja"', response.text)
        self.assertIn("/static/translator.js", response.text)

    def test_japanese_correction_revalidates_spelling_and_preserves_original_action_values(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        with _web_client() as client:
            container = _FakeContainer(workflow=workflow)
            client.workflow_container = container
            profiles = _service(client, StudyProfileRepository)
            japanese = _japanese_profile(owner_user_id=TEST_WEB_USER_ID)
            profiles.upsert_profile(japanese)
            original = client.post("/translate", data={"message_text": "小说家", "target_language": "ja"})
            self.assertEqual(original.status_code, 200)
            self.assertIn("Reading unavailable for: 说家.", original.text)
            self.assertIn("Use 小説家", original.text)
            self.assertIn("Add original to Anki", original.text)
            self.assertIn("Pronounce original", original.text)
            self.assertIn('name="source_text_for_anki" hidden>小说家</textarea>', original.text)
            data = {"original_text": "小说家", "corrected_text": "小説家", "study_target": japanese.profile_id}
            forged = client.post("/translate/correct", data=data, headers={"x-csrf-token": "forged"})
            self.assertEqual(forged.status_code, 403)
            tampered = client.post("/translate/correct", data={**data, "corrected_text": "猫"})
            self.assertEqual(tampered.status_code, 400)
            self.assertIn("no longer available", tampered.text)
            self.assertEqual(len(provider.calls), 1)
            chinese = _chinese_profile(owner_user_id=TEST_WEB_USER_ID)
            profiles.upsert_profile(chinese)
            profiles.select_profile_for_user(TEST_WEB_USER_ID, chinese.profile_id)
            corrected = client.post("/translate/correct", data=data)
            self.assertEqual(corrected.status_code, 200)
            self.assertIn("小説家（しょうせつか · shousetsuka）", corrected.text)
            self.assertIn('name="source_text_for_anki" hidden>小説家</textarea>', corrected.text)
            self.assertIn(f'name="study_target" value="{japanese.profile_id}"', corrected.text)
            self.assertNotIn('action="/translate/correct"', corrected.text)
            self.assertEqual(profiles.selected_profile_for_user(TEST_WEB_USER_ID).profile_id, chinese.profile_id)
            self.assertEqual(container.add_workflow.calls, [])
            provider.fail = True
            failed = client.post("/translate/correct", data=data)
            self.assertEqual(failed.status_code, 400)
            self.assertIn("unavailable", failed.text)
            self.assertNotIn("private provider diagnostic", failed.text)

    def test_japanese_correction_requires_available_owned_profile_before_translation(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        with _web_client() as client:
            client.workflow_container = _FakeContainer(workflow=workflow)
            profiles = _service(client, StudyProfileRepository)
            foreign = _japanese_profile(owner_user_id=2)
            profiles.upsert_profile(foreign)
            for target in ("", "deleted-profile", foreign.profile_id):
                with self.subTest(target=target):
                    response = client.post("/translate/correct", data={
                        "original_text": "小说家", "corrected_text": "小説家", "study_target": target,
                    })
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("Select an available Japanese study target", response.text)
                    self.assertNotIn(foreign.profile_id, response.text)
            self.assertEqual(provider.calls, [])

    def test_translate_submit_requires_explicit_japanese_target(self) -> None:
        workflow = _FakeTranslationWorkflow(
            TranslationResult(
                source_language=language_info('en'),
                target_language=language_info('ja'),
                study_language=language_info("ja"),
                translated_text="\u732b",
                source_text_for_anki="\u732b",
                reading=TranslationReading("\u732b", "\u306d\u3053"),
            )
        )
        with _web_client() as client:
            client.workflow_container = _FakeContainer(workflow=workflow)
            response = client.post(
                "/translate",
                data={
                    "message_text": "cat",
                    "target_language": "ja",
                },
            )
            profiles = _service(client, StudyProfileRepository).list_profiles()

        japanese_profiles = [
            profile
            for profile in profiles
            if profile.language_pack_id == "japanese"
        ]
        self.assertEqual(response.status_code, 400)
        self.assertEqual(workflow.calls, [])
        self.assertEqual(japanese_profiles, [])
        self.assertIn("Create the Japanese study target", response.text)

    def test_translate_submit_returns_chat_turn_with_actions(self) -> None:
        workflow = _FakeTranslationWorkflow(
            TranslationResult(
                source_language=language_info('en'),
                target_language=language_info('ja'),
                study_language=language_info("ja"),
                translated_text="\u732b",
                source_text_for_anki="\u732b",
                reading=TranslationReading("\u732b", "\u306d\u3053"),
            )
        )
        with _web_client() as client:
            client.workflow_container = _FakeContainer(workflow=workflow)
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=None))
            response = client.post(
                "/translate",
                data={
                    "message_text": "cat",
                    "target_language": "ja",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(workflow.calls, [("cat", "ja")])
        self.assertIn("chat-message-user", response.text)
        self.assertIn("English to Japanese", response.text)
        self.assertIn("Add to Anki", response.text)
        self.assertIn("Pronunciation", response.text)
        self.assertIn('name="study_target" value="web-test-japanese"', response.text)

    def test_translation_uses_active_profile_or_override_even_for_kana_without_writes(self) -> None:
        provider = Mock()
        provider.translate.return_value = "translated"
        reading = Mock()
        reading.format.return_value = "reading"
        from anki_builder_app.content.translation import TranslationReading
        reading.analyze.return_value = TranslationReading("reading", "reading")
        evidence = Mock()
        workflow = TranslationWorkflow(
            LanguageDirectionDetector(translation_languages(evidence=evidence), NoLanguageMatch()), provider,
            translation_languages(chinese=reading, japanese=reading),
        )
        with _web_client() as client:
            profiles = _service(client, StudyProfileRepository)
            japanese = _japanese_profile(owner_user_id=TEST_WEB_USER_ID)
            chinese = _chinese_profile(owner_user_id=TEST_WEB_USER_ID)
            for profile in (japanese, chinese):
                profiles.upsert_profile(profile)
            profiles.select_profile_for_user(TEST_WEB_USER_ID, japanese.profile_id)
            before = profiles.list_profiles()
            container = _FakeContainer(workflow=workflow)
            client.workflow_container = container

            page = client.get("/translate")
            self.assertIn('<option value="ja" selected', page.text)
            for override, source, label in (("", "JA", "Japanese"), ("zh", "ZH", "Chinese")):
                with self.subTest(override=override):
                    response = client.post("/translate", data={"message_text": "猫が好きです", "target_language": override})
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(f"{label} to English", response.text)
                    provider.translate.assert_called_with("猫が好きです", "en-US", source_lang=source)
                    self.assertEqual(profiles.selected_profile_for_user(TEST_WEB_USER_ID).profile_id, japanese.profile_id)

            profiles.select_profile_for_user(TEST_WEB_USER_ID, chinese.profile_id)
            response = client.post("/translate", data={"message_text": "猫が好きです"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("Chinese to English", response.text)
            provider.translate.assert_called_with("猫が好きです", "en-US", source_lang="ZH")
            self.assertEqual(profiles.list_profiles(), before)
            self.assertEqual(container.add_workflow.calls, [])
            evidence.has_exact_entry.assert_not_called()

    def test_translate_submit_reuses_existing_user_owned_japanese_target(self) -> None:
        workflow = _FakeTranslationWorkflow(
            TranslationResult(
                source_language=language_info('en'),
                target_language=language_info('ja'),
                study_language=language_info("ja"),
                translated_text="\u732b",
                source_text_for_anki="\u732b",
                reading=TranslationReading("\u732b", "\u306d\u3053"),
            )
        )
        with _web_client() as client:
            client.get("/profiles")
            user_id = TEST_WEB_USER_ID
            client.workflow_container = _FakeContainer(workflow=workflow)
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=user_id))
            response = client.post(
                "/translate",
                data={
                    "message_text": "cat",
                    "target_language": "ja",
                },
            )
            japanese_profiles = [
                profile
                for profile in _service(client, StudyProfileRepository).list_profiles()
                if profile.owner_user_id == user_id and profile.language_pack_id == "japanese"
            ]

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(japanese_profiles), 1)
        self.assertEqual(japanese_profiles[0].profile_id, "web-test-japanese")
        self.assertIn('name="study_target" value="web-test-japanese"', response.text)

    def test_translate_add_uses_selected_study_target(self) -> None:
        add_workflow = _FakeAddCardsWorkflow()
        with _web_client() as client:
            client.workflow_container = _FakeContainer(add_workflow=add_workflow)
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=None))
            response = client.post(
                "/translate/add",
                data={
                    "source_text_for_anki": "\u732b",
                    "card_language_code": "ja",
                    "study_target": "web-test-japanese",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(add_workflow.calls, [("\u732b", "web-test-japanese")])
        self.assertIn("chat-message-success", response.text)

    def test_translate_pronunciation_uses_translation_audio_service(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "translation.mp3"
            audio_path.write_bytes(b"mp3")
            audio_service = _FakeTranslationAudioService(audio_path)
            with _web_client() as client:
                client.workflow_container = _FakeContainer(audio_service=audio_service)
                _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=None))
                response = client.post(
                    "/translate/pronunciation",
                    data={
                        "source_text_for_anki": "\u732b",
                        "card_language_code": "ja",
                        "study_target": "web-test-japanese",
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(audio_service.calls, [("\u732b", "ja")])
        self.assertIn("Pronunciation", response.text)
        self.assertIn("/preview-media/", response.text)

    def test_translate_pronunciation_uses_effective_profile_language_for_stale_target_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            audio_path = Path(temp_dir) / "translation.mp3"
            audio_path.write_bytes(b"mp3")
            audio_service = _FakeTranslationAudioService(audio_path)
            stale_profile = StudyProfile(
                profile_id="web-stale-japanese",
                display_name="Japanese Test",
                anki_runtime_id="primary",
                deck_name="Japanese::Test",
                model_name="Japanese JSON Vocab",
                source_language="en",
                target_language="",
                language_pack_id="japanese",
                card_template_id="japanese-vocab-v1",
            )
            with _web_client() as client:
                client.workflow_container = _FakeContainer(audio_service=audio_service)
                _service(client, StudyProfileRepository).upsert_profile(stale_profile)
                response = client.post(
                    "/translate/pronunciation",
                    data={
                        "source_text_for_anki": "\u5148\u751f",
                        "card_language_code": "ja",
                        "study_target": "web-stale-japanese",
                    },
                )
                mismatch = client.post(
                    "/translate/pronunciation",
                    data={
                        "source_text_for_anki": "\u5148\u751f",
                        "card_language_code": "zh",
                        "study_target": "web-stale-japanese",
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(mismatch.status_code, 400)
        self.assertEqual(audio_service.calls, [("\u5148\u751f", "ja")])
        self.assertIn("matching study target", mismatch.text)

    def test_browse_page_shows_deck_selector_and_overview(self) -> None:
        with _web_client() as client:
            _activate_profile(
                client,
                _japanese_profile(owner_user_id=TEST_WEB_USER_ID),
            )
            response = client.get("/browse?deck=Japanese::Test")

        self.assertEqual(response.status_code, 200)
        self.assertIn("<h2>Notes</h2>", response.text)
        self.assertIn("Available Decks", response.text)
        self.assertIn("Japanese::Test", response.text)
        self.assertIn("Apply", response.text)
        self.assertIn('name="study_target"', response.text)
        self.assertIn("<select name=\"deck\">", response.text)
        self.assertIn('name="q"', response.text)
        self.assertIn('name="sort"', response.text)
        self.assertIn('name="page_size"', response.text)
        self.assertIn("<th>Total</th>", response.text)

    def test_browse_page_hides_empty_decks(self) -> None:
        original_invoke = FakeAnkiConnectClient.invoke

        def fake_invoke(self, action: str, params: dict | None = None):
            payload = params or {}
            if action == "deckNames":
                return ["Japanese", "Chinese", "Default", "Japanese::Discord Additions"]
            if action == "getDeckStats":
                totals = {
                    "Japanese": 13,
                    "Chinese": 7,
                    "Default": 0,
                    "Japanese::Discord Additions": 0,
                }
                return {
                    str(index): {
                        "name": deck_name,
                        "new_count": 0,
                        "learn_count": 0,
                        "review_count": totals.get(deck_name, 0),
                        "total_in_deck": totals.get(deck_name, 0),
                    }
                    for index, deck_name in enumerate(payload.get("decks", []), start=1)
                }
            return original_invoke(self, action, params)

        with patch.object(FakeAnkiConnectClient, "invoke", fake_invoke):
            with _web_client() as client:
                _activate_profile(
                    client,
                    _japanese_profile(owner_user_id=TEST_WEB_USER_ID),
                )
                response = client.get("/browse?deck=Default")

        self.assertEqual(response.status_code, 200)
        self.assertIn('<option value="Chinese">Chinese</option>', response.text)
        self.assertIn('<option value="Japanese">Japanese</option>', response.text)
        self.assertNotIn('<option value="Default">Default</option>', response.text)
        self.assertNotIn("<li>Default</li>", response.text)
        self.assertNotIn("Japanese::Discord Additions", response.text)

    def test_browse_and_edit_pages_play_existing_note_audio(self) -> None:
        original_invoke = FakeAnkiConnectClient.invoke

        def fake_invoke(self, action: str, params: dict | None = None):
            payload = params or {}
            if action == "findNotes":
                return [42]
            if action == "notesInfo":
                return [_note_info(42)]
            if action == "retrieveMediaFile":
                filename = str(payload.get("filename", ""))
                return base64.b64encode(f"audio:{filename}".encode("ascii")).decode("ascii")
            return original_invoke(self, action, params)

        with patch.object(FakeAnkiConnectClient, "invoke", fake_invoke):
            with _web_client() as client:
                _activate_profile(
                    client,
                    _chinese_profile(
                        owner_user_id=TEST_WEB_USER_ID,
                        deck_name="Chinese Test::Imported",
                    ),
                )
                browse = client.get("/browse?deck=Chinese Test::Imported")
                edit = client.get("/notes/42")
                media_match = re.search(r'src="(/anki-media/[^"]+)"', browse.text)
                media = client.get(media_match.group(1) if media_match else "/anki-media/missing")

        self.assertEqual(browse.status_code, 200)
        self.assertIn("<th>Audio</th>", browse.text)
        self.assertIn("<audio", browse.text)
        self.assertIn("/anki-media/", browse.text)
        self.assertEqual(edit.status_code, 200)
        self.assertIn("<h3>Audio</h3>", edit.text)
        self.assertIn("Word", edit.text)
        self.assertIn("Sentence", edit.text)
        self.assertEqual(media.status_code, 200)
        self.assertEqual(media.content, b"audio:word.mp3")

    def test_admin_page_and_acting_user_use_canonical_profiles(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _upsert_app_user(client, 88888, "Explicit Admin User")
            _service(client, StudyProfileRepository).upsert_profile(
                StudyProfile(
                    profile_id="other-user-ja",
                    display_name="Other Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Other",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=12345,
                )
            )

            admin_redirect = client.get("/admin", follow_redirects=False)
            admin = client.get("/admin/users")
            acting_user = client.post(
                "/admin/acting-user",
                data={"user_id": "12345"},
                follow_redirects=False,
            )
            profiles = client.get("/profiles")

        self.assertEqual(admin_redirect.status_code, 303)
        self.assertEqual(admin_redirect.headers["location"], "/admin/users")
        self.assertIn("Acting User", admin.text)
        self.assertIn("Anki Endpoints", admin.text)
        self.assertIn("Study Targets", admin.text)
        self.assertIn("Other Japanese", admin.text)
        self.assertIn("Explicit Admin User", admin.text)
        self.assertEqual(acting_user.status_code, 303)
        self.assertIn("Other Japanese", profiles.text)

    def test_admin_page_reads_canonical_state_without_projection_tables(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=12345))
            admin = client.get("/admin/users")
            with sqlite3.connect(_service(client, RuntimeDatabase).path) as connection:
                projection_tables = {
                    str(row[0])
                    for row in connection.execute(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'table'
                          AND name IN ('web_app_users', 'web_anki_endpoints', 'web_study_targets')
                        """
                    )
                }

        self.assertEqual(admin.status_code, 200)
        self.assertIn("Japanese::Test", admin.text)
        self.assertEqual(projection_tables, set())

    def test_admin_discord_id_update_migrates_user_state(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=12345))
            _register_account(client,
                discord_user_id=12345,
                display_label="Old Discord",
                sync_state={"syncKey": "secret"},
            )
            app_user_id = _app_user_id(client, 12345)
            _service(client, SqliteAnkiUserSyncQueueRepository).enqueue(
                app_user_id=app_user_id,
                profile_count=1,
            )

            response = client.post(
                "/admin/users/12345/discord-id",
                data={"discord_user_id": "67890"},
                follow_redirects=False,
            )
            profile = _service(client, StudyProfileRepository).profile_by_id("web-test-japanese")
            account = _account_for_discord(client, 67890)
            jobs = _service(client, SqliteAnkiUserSyncQueueRepository).list_jobs()

        self.assertEqual(response.status_code, 303)
        self.assertEqual(profile.owner_user_id, 67890)
        self.assertIsNotNone(account)
        self.assertEqual(jobs[0].app_user_id, app_user_id)

    def test_admin_add_edit_and_delete_user_hard_deletes_app_state(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            add = client.post(
                "/admin/users",
                data={"user_id": "12345", "display_name": "Admin User"},
                follow_redirects=False,
            )
            rename = client.post(
                "/admin/users/12345/name",
                data={"display_name": "Renamed User"},
                follow_redirects=False,
            )
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=12345))
            _register_account(client,
                discord_user_id=12345,
                display_label="Delete Me",
                sync_state={"syncKey": "delete"},
            )
            _service(client, SqliteAnkiUserSyncQueueRepository).enqueue(
                app_user_id=_app_user_id(client, 12345),
                profile_count=1,
            )
            runtime_dir = _service(client, AppConfig).paths.profile_runtime_dir("web-test-japanese")
            runtime_dir.mkdir(parents=True)

            delete = client.post(
                "/admin/users/12345/delete",
                data={"confirm_user_id": "12345"},
                follow_redirects=False,
            )
            admin = client.get("/admin/users")
            deleted_profile = _service(client, StudyProfileRepository).profile_by_id("web-test-japanese")
            deleted_account = _account_for_discord(client, 12345)
            deleted_jobs = _service(client, SqliteAnkiUserSyncQueueRepository).list_jobs()
            runtime_exists = runtime_dir.exists()

        self.assertEqual(add.status_code, 303)
        self.assertEqual(rename.status_code, 303)
        self.assertEqual(delete.status_code, 303)
        self.assertNotIn("Renamed User", admin.text)
        self.assertIsNone(deleted_profile)
        self.assertIsNone(deleted_account)
        self.assertEqual(deleted_jobs, [])
        self.assertFalse(runtime_exists)

    def test_admin_deletes_one_user_target_and_repairs_owner_selection(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            profiles = _service(client, StudyProfileRepository)
            deleted_profile = _japanese_profile(owner_user_id=12345)
            replacement = replace(
                deleted_profile,
                profile_id="web-test-japanese-backup",
                display_name="Japanese Backup",
                deck_name="Japanese::Backup",
            )
            profiles.upsert_profile(deleted_profile)
            profiles.upsert_profile(replacement)
            _register_account(
                client,
                discord_user_id=12345,
                display_label="Target Owner",
                sync_state={"syncKey": "target-owner"},
            )
            profiles.select_profile_for_user(
                12345,
                deleted_profile.profile_id,
            )

            admin = client.get("/admin/users")
            rejected = client.post(
                "/admin/users/12345/targets/web-test-japanese/delete",
                data={"confirm_target_id": "wrong"},
                follow_redirects=False,
            )
            retained_after_rejection = profiles.profile_by_id(
                deleted_profile.profile_id
            )
            deleted = client.post(
                "/admin/users/12345/targets/web-test-japanese/delete",
                data={"confirm_target_id": "web-test-japanese"},
                follow_redirects=False,
            )
            selected = profiles.selected_profile_for_user(12345)
            retained_replacement = profiles.profile_by_id(
                replacement.profile_id
            )
            removed_profile = profiles.profile_by_id(
                deleted_profile.profile_id
            )
            retained_user = _service(
                client,
                UserIdentityRepository,
            ).user_for_identity(DISCORD_IDENTITY_PROVIDER, "12345")

        self.assertIn(
            'action="/admin/users/12345/targets/web-test-japanese/delete"',
            admin.text,
        )
        self.assertIn("confirm+target+deletion", rejected.headers["location"])
        self.assertIsNotNone(retained_after_rejection)
        self.assertIn("Anki+deck+Japanese%3A%3ATest", deleted.headers["location"])
        self.assertIsNone(removed_profile)
        self.assertEqual(selected, retained_replacement)
        self.assertIsNotNone(retained_user)

    def test_admin_settings_export_and_import_remap_to_selected_user(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _upsert_app_user(client, 12345, "Source User")
            _service(client, StudyProfileRepository).upsert_profile(_japanese_profile(owner_user_id=12345))
            _service(client, StudyProfileRepository).select_profile_for_user(12345, "web-test-japanese")
            _register_account(client,
                discord_user_id=12345,
                display_label="Source Anki",
                sync_state={"syncKey": "source", "hostNum": 1},
            )
            _upsert_app_user(client, 67890, "Destination User")
            _register_account(
                client,
                discord_user_id=67890,
                display_label="Destination Anki",
                sync_state={"syncKey": "destination", "hostNum": 2},
            )

            export = client.get("/admin/users/12345/settings/export")
            bundle = json.loads(export.text)
            import_response = client.post(
                "/admin/users/67890/settings/import",
                files={"settings": ("settings.json", export.content, "application/json")},
                follow_redirects=False,
            )
            imported_profile = _service(client, StudyProfileRepository).default_profile_for_user_language(
                67890,
                "japanese",
            )
            imported_account = _account_for_discord(client, 67890)

        self.assertEqual(export.status_code, 200)
        self.assertEqual(bundle["kind"], "anki-builder.user-settings")
        self.assertEqual(bundle["source_user_id"], 12345)
        self.assertNotIn("last_sync_error", export.text)
        self.assertEqual(import_response.status_code, 303)
        self.assertIsNotNone(imported_profile)
        self.assertEqual(
            imported_profile.profile_id,
            "web-67890-web-test-japanese",
        )
        self.assertEqual(imported_profile.owner_user_id, 67890)
        self.assertEqual(imported_profile.deck_name, "Japanese::Test")
        self.assertIsNotNone(imported_account)
        self.assertEqual(imported_account.display_label, "Source Anki")
        self.assertEqual(imported_account.registration_payload, {"hostNum": 1, "syncKey": "source"})

    def test_admin_sync_all_queues_every_registered_user(self) -> None:
        with _web_client() as client:
            client.get("/profiles")
            _register_account(client,
                discord_user_id=111,
                display_label="One",
                sync_state={"syncKey": "one"},
            )
            _register_account(client,
                discord_user_id=222,
                display_label="Two",
                sync_state={"syncKey": "two"},
            )

            response = client.post("/admin/sync-all", follow_redirects=False)
            jobs = _service(client, SqliteAnkiUserSyncQueueRepository).list_jobs()
            app_user_ids = {_app_user_id(client, 111), _app_user_id(client, 222)}

        self.assertEqual(response.status_code, 303)
        self.assertEqual({job.app_user_id for job in jobs}, app_user_ids)


def _register_account(
    client: LiveWebTestClient,
    *,
    discord_user_id: int,
    display_label: str,
    sync_state: object,
) -> AnkiAccount:
    identities = _service(client, UserIdentityRepository)
    accounts = _service(client, AnkiAccountRepository)
    app_user = identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        display_label,
    )
    existing = accounts.account_for_user(app_user.id)
    return accounts.upsert_account(
        AnkiAccount(
            account_id=existing.account_id if existing else f"user-{app_user.id}",
            app_user_id=app_user.id,
            display_label=display_label,
            anki_runtime_id="primary",
            anki_profile_name=f"AnkiBuilderUser-{int(discord_user_id)}",
            registration_status="registered",
            sync_status=existing.sync_status if existing else "idle",
            last_sync_at=existing.last_sync_at if existing else "",
            last_sync_error=existing.last_sync_error if existing else "",
            registration_payload_json=json.dumps(sync_state, sort_keys=True),
            created_at=existing.created_at if existing else "",
            updated_at=existing.updated_at if existing else "",
        )
    )


def _upsert_app_user(
    client: LiveWebTestClient,
    discord_user_id: int,
    display_name: str,
) -> None:
    identities = _service(client, UserIdentityRepository)
    app_user = identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        display_name,
    )
    identities.update_user(app_user.id, display_name)


def _account_for_discord(
    client: LiveWebTestClient,
    discord_user_id: int,
) -> AnkiAccount | None:
    identities = _service(client, UserIdentityRepository)
    accounts = _service(client, AnkiAccountRepository)
    app_user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
    )
    return accounts.account_for_user(app_user.id) if app_user is not None else None


def _app_user_id(client: LiveWebTestClient, discord_user_id: int) -> int:
    identities = _service(client, UserIdentityRepository)
    app_user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
    )
    if app_user is None:
        raise AssertionError(f"missing app user for Discord id {discord_user_id}")
    return app_user.id


def _start_registration(client: CsrfTestClient):
    requested = client.post(
        "/admin/anki-registration/start",
        follow_redirects=False,
    )
    if requested.status_code != 303:
        return requested
    return client.post(
        "/admin/anki-registration/accept",
        follow_redirects=False,
    )


def _service(client: LiveWebTestClient, dependency: type[T]) -> T:
    return client.app.state.dishka_container.get(dependency)


@contextmanager
def _web_client(*, select_user: bool = True) -> Iterator[LiveWebTestClient]:
    with tempfile.TemporaryDirectory() as temp_dir:
        with patch.dict(
            "os.environ",
            {
                "ANKI_BUILDER_ENV": "test",
                "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                "ANKI_REGISTRATION_INSTANCES_JSON": (
                    '[{"id":"test-registration","anki_connect_url":"http://registration:8765",'
                    '"vnc_host":"registration","vnc_port":5900}]'
                ),
                "ANKI_SYNC_QUEUE_ENABLED": "false",
                "ANKI_DRY_RUN": "true",
            },
            clear=False,
        ):
            initialize_runtime_database()
            app = create_app()
            with CsrfTestClient(app) as client:
                # Synthetic initial reset proof. Web requests must not perform
                # Kubernetes cleanup themselves or assume a seeded desktop is clean.
                registration = _service(client, RegistrationRepository)
                claim = registration.claim_instance_cleanup("test-registration")
                ticket = RegistrationResetTicket("test-registration", "deployment", "old-pod", "old-uid")
                registration.save_reset_ticket(claim, ticket)
                registration.complete_instance_replacement(claim, ticket, "new-uid")
                identity = _service(client, UserIdentityRepository).ensure_user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(TEST_WEB_USER_ID),
                    "Test Web User",
                )
                if select_user:
                    client.get("/admin/users")
                    config = _service(client, WebConfig)
                    session_id = client.cookies.get(config.session_cookie_name)
                    if not session_id:
                        raise AssertionError("web session cookie was not created")
                    _service(client, OperatorSessionRepository).select_user(
                        session_id=session_id,
                        selected_app_user_id=identity.id,
                    )
                def test_dependencies(connection):
                    dependencies = web_dependencies(connection)
                    if client.workflow_container is None:
                        return dependencies
                    return replace(
                        dependencies,
                        application_container=client.workflow_container,
                    )
                with (
                    patch.object(
                        add_routes,
                        "web_dependencies",
                        side_effect=test_dependencies,
                    ),
                    patch.object(
                        translation_routes,
                        "web_dependencies",
                        side_effect=test_dependencies,
                    ),
                ):
                    yield client


def _japanese_profile(owner_user_id: int | None) -> StudyProfile:
    return StudyProfile(
        profile_id="web-test-japanese",
        display_name="Japanese Test",
        anki_runtime_id="primary",
        deck_name="Japanese::Test",
        model_name="Japanese JSON Vocab",
        source_language="en",
        target_language="ja",
        language_pack_id="japanese",
        card_template_id="japanese-vocab-v1",
        owner_user_id=owner_user_id,
    )


def _chinese_profile(
    owner_user_id: int,
    *,
    deck_name: str = "Chinese",
) -> StudyProfile:
    return StudyProfile(
        profile_id="web-test-chinese",
        display_name="Chinese Test",
        anki_runtime_id="primary",
        deck_name=deck_name,
        model_name="Chinese JSON Vocab+++",
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        owner_user_id=owner_user_id,
    )


def _activate_profile(
    client: LiveWebTestClient,
    profile: StudyProfile,
) -> None:
    owner_user_id = profile.owner_user_id
    if owner_user_id is None:
        raise ValueError("active integration-test profile must be user-owned")
    profiles = _service(client, StudyProfileRepository)
    profiles.upsert_profile(profile)
    identities = _service(client, UserIdentityRepository)
    accounts = _service(client, AnkiAccountRepository)
    app_user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(owner_user_id),
    )
    if app_user is None:
        raise AssertionError("active integration-test user was not persisted")
    account = accounts.account_for_user(app_user.id)
    if account is None:
        raise AssertionError("active integration-test account was not persisted")
    accounts.upsert_account(
        replace(
            account,
            registration_status="registered",
            registration_payload_json=json.dumps(
                {"syncKey": "integration-test-sync-key"},
                sort_keys=True,
            ),
        )
    )
    profiles.set_default_profile_for_user_language(
        owner_user_id,
        profile.profile_id,
    )
    profiles.select_profile_for_user(owner_user_id, profile.profile_id)


def _note_info(note_id: int) -> dict:
    return {
        "noteId": note_id,
        "fields": {
            "NoteKey": {"value": "\u6e2c\u8a66|\u6d4b\u8bd5|noun|ce4 shi4"},
            "Traditional": {"value": "\u6e2c\u8a66"},
            "Simplified": {"value": "\u6d4b\u8bd5"},
            "POS": {"value": "noun"},
            "Pinyin": {"value": "ce4 shi4"},
            "Audio": {"value": "[sound:word.mp3]"},
            "SentenceAudio": {"value": "[sound:sentence.mp3]"},
            "Definition": {"value": "test"},
            "ExampleFrag": {"value": "\u9019\u662f\u6e2c\u8a66\u3002"},
            "Image": {"value": ""},
            "ImageFront": {"value": ""},
            "AltForms": {"value": ""},
            "Notes": {"value": ""},
        },
    }


class _FakeTranslationWorkflow:
    def __init__(self, result: TranslationResult | None) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    def translate_message(self, text: str, target_language: str = "zh") -> TranslationResult | None:
        self.calls.append((text, target_language))
        return self.result


class _FakeAddCardsWorkflow:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.profile_id = ""

    def upsert(self, terms: str, _user_id: int, _guild_id: int | None) -> UpsertSummary:
        self.calls.append((terms, self.profile_id))
        return UpsertSummary(
            parsed_terms=[terms],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=[f"added {terms}"],
            positioning_results=[],
            mutation=no_change_mutation(MutationIdentity("web-test")),
        )


class _FakeTranslationAudioService:
    def __init__(self, audio_path: Path) -> None:
        self.audio_path = audio_path
        self.calls: list[tuple[str, str]] = []

    def synthesize_pronunciation(self, text: str, card_language_code: str = "zh"):
        self.calls.append((text, card_language_code))
        return "[sound:translation.mp3]", self.audio_path


class _FakeRequestContainer:
    def __init__(self, parent: "_FakeContainer", profile_id: str) -> None:
        self.parent = parent
        self.profile_id = profile_id

    def __enter__(self) -> "_FakeRequestContainer":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        return None

    def get(self, dependency):
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is AddCardsWorkflow:
            self.parent.add_workflow.profile_id = self.profile_id
            return self.parent.add_workflow
        if dependency is TranslationAudioService:
            return self.parent.audio_service
        raise LookupError(dependency)


class _FakeContainer:
    def __init__(
        self,
        *,
        workflow: _FakeTranslationWorkflow | None = None,
        add_workflow: _FakeAddCardsWorkflow | None = None,
        audio_service: _FakeTranslationAudioService | None = None,
    ) -> None:
        self.workflow = workflow
        self.add_workflow = add_workflow or _FakeAddCardsWorkflow()
        self.audio_service = audio_service

    def get(self, dependency):
        if dependency is TranslationLanguageRegistry:
            return translation_languages()
        if dependency is TranslationWorkflow:
            return self.workflow
        raise LookupError(dependency)

    def __call__(self, context: dict[type, object]) -> _FakeRequestContainer:
        request_context = next(iter(context.values()))
        return _FakeRequestContainer(self, getattr(request_context, "profile_id", ""))

    def close(self) -> None:
        return None
