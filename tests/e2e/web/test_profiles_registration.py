"""Browser-level web profile and registration flows."""

from __future__ import annotations

from anki_builder_app.content.translation import TranslationReading
from tests.helpers.translation import language_info

import os
import re
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from anki_builder_app.configuration.runtime import load_bot_config
from anki_builder_app.anki_runtime.errors import AnkiAdmissionTimeoutError
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.content.translation import TranslationResult, TranslationWorkflow
from anki_builder_app.content.translation.workflow import DeepLTranslator
from anki_builder_app.interfaces.web.app import create_app
from tests.helpers.canonical_users import seed_registered_account
from anki_builder_app.libs.anki_connect import FakeAnkiConnectClient
from anki_builder_app.persistence.bootstrap import initialize_runtime_database
from anki_builder_app.registration.models import RegistrationResetTicket
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.defaults import default_study_target_defaults
from tests.helpers.canonical_users import canonical_user_adapters_for_database
from tests.helpers.web_server import RunningWebServer

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - exercised only without dev dependencies
    expect = None
    sync_playwright = None


class WebProfilesRegistrationE2ETests(unittest.TestCase):
    """Verify core web workflows through a real browser."""

    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            _browser_unavailable("playwright is not installed")
        cls._playwright = sync_playwright().start()
        try:
            cls._browser = cls._playwright.chromium.launch()
        except Exception as exc:
            cls._playwright.stop()
            _browser_unavailable(f"Playwright Chromium is not installed: {exc}")

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_browser"):
            cls._browser.close()
        if hasattr(cls, "_playwright"):
            cls._playwright.stop()

    def test_add_waiting_disables_duplicate_submit_and_restores_retry_form(self) -> None:
        seed_registered_account(
            self.identities,
            self.accounts,
            load_bot_config(),
            discord_user_id=self.web_user_id,
            display_label="E2E queue user",
            registration_payload={"syncKey": "e2e-queue-sync-key"},
        )
        started = threading.Event()
        finish = threading.Event()

        def busy_write(*args, **kwargs):
            started.set()
            if not finish.wait(10):
                raise AssertionError("test did not release the controlled Anki wait")
            raise AnkiAdmissionTimeoutError("private provider detail")

        with patch.object(AddCardsWorkflow, "upsert", side_effect=busy_write) as write:
            self.page.goto(f"{self.base_url}/addcards")
            self.page.select_option('select[name="study_target"]', "e2e-owned-chinese")
            self.page.locator('textarea[name="terms"]').fill("retained example")
            selected_target = self.page.locator('select[name="study_target"]').input_value()
            try:
                # Capture the pending state in the submit task: subsequent
                # browser locators wait for this intentionally pending POST.
                pending = self.page.locator("#addcards-form").evaluate(
                    """form => {
                        const button = form.querySelector('button[type="submit"]');
                        const status = document.querySelector('#addcards-pending');
                        button.click();
                        return {
                            disabled: button.disabled,
                            visible: !status.hidden && status.getBoundingClientRect().height > 0,
                            duplicateAllowed: form.dispatchEvent(new Event('submit', {
                                cancelable: true, bubbles: true
                            })),
                        };
                    }"""
                )
                self.assertTrue(started.wait(5))
                self.assertEqual(
                    pending,
                    {"disabled": True, "visible": True, "duplicateAllowed": False},
                )
                with self.page.expect_navigation(wait_until="domcontentloaded"):
                    finish.set()
                expect(self.page.get_by_role("alert")).to_contain_text("waiting limit")
                expect(self.page.locator('textarea[name="terms"]')).to_have_value("retained example")
                expect(self.page.locator('select[name="study_target"]')).to_have_value(selected_target)
                expect(self.page.get_by_role("button", name="Add or Update", exact=True)).to_be_enabled()
                self.assertNotIn("private provider detail", self.page.content())
                write.assert_called_once()
            finally:
                finish.set()

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        runtime_dir = Path(self._temp_dir.name)
        web_user_id = 120000000000000101
        self._env = patch.dict(
            os.environ,
            {
                "ANKI_BUILDER_RUNTIME_DIR": str(runtime_dir),
                "MEDIA_DIR": str(runtime_dir / "media"),
                "IMAGE_MAP_PATH": str(runtime_dir / "image_map.json"),
                "ANKI_CONNECT_URL": "http://127.0.0.1:8765",
                "ANKI_DRY_RUN": "true",
                "DEEPL_API_KEY": "fixture",
                "ANKI_SYNC_QUEUE_ENABLED": "false",
                "ANKI_REGISTRATION_INSTANCES_JSON": (
                    '[{"id":"test-registration","anki_connect_url":"http://registration:8765",'
                    '"vnc_host":"registration","vnc_port":5900}]'
                ),
            },
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        database = initialize_runtime_database()
        user_adapters = canonical_user_adapters_for_database(database)
        self.identities = user_adapters.identities
        self.accounts = user_adapters.accounts
        self.profiles = user_adapters.profile_repository()
        self.web_user_id = web_user_id
        defaults = default_study_target_defaults().for_language("chinese")
        owned_profile = StudyProfile(
            profile_id="e2e-owned-chinese",
            display_name="E2E Chinese",
            anki_runtime_id="primary",
            deck_name=defaults.deck_name,
            model_name=defaults.model_name,
            lookup_deck_name=defaults.deck_name,
            source_language=defaults.source_language,
            target_language=defaults.target_language,
            language_pack_id=defaults.language_pack_id,
            card_template_id=defaults.card_template_id,
            owner_user_id=web_user_id,
        )
        self.profiles.upsert_profile(owned_profile)
        self.profiles.set_default_profile_for_user_language(
            web_user_id,
            owned_profile.profile_id,
        )
        self.profiles.select_profile_for_user(
            web_user_id,
            owned_profile.profile_id,
        )
        application = create_app()
        registration = application.state.dishka_container.get(
            RegistrationRepository
        )
        claim = registration.claim_instance_cleanup("test-registration")
        ticket = RegistrationResetTicket(
            "test-registration",
            "deployment",
            "old-pod",
            "old-uid",
        )
        registration.save_reset_ticket(claim, ticket)
        registration.complete_instance_replacement(claim, ticket, "new-uid")
        self._server = RunningWebServer(application)
        self._server.start()
        self.addCleanup(self._server.close)
        self.base_url = self._server.base_url
        self.context = self._browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.goto(f"{self.base_url}/admin/users")
        self.page.select_option('select[name="user_id"]', str(web_user_id))
        self.page.get_by_role("button", name="Select user").click()

    def test_profiles_page_renders_default_profile(self) -> None:
        self.page.goto(f"{self.base_url}/profiles")

        expect(self.page.get_by_role("heading", name="Study Targets")).to_be_visible()
        expect(self.page.locator("tr", has_text="default-chinese")).to_contain_text("Default Chinese")
        expect(self.page.get_by_role("link", name="Translate")).to_be_visible()
        expect(self.page.get_by_role("link", name="Anki Setup")).to_be_visible()
        expect(self.page.get_by_role("link", name="Targets")).to_be_visible()

    def test_operational_layout_is_safe_at_desktop_and_mobile(self) -> None:
        for viewport in (
            {"width": 1440, "height": 900},
            {"width": 390, "height": 844},
        ):
            with self.subTest(viewport=viewport):
                self.page.set_viewport_size(viewport)
                self.page.goto(f"{self.base_url}/profiles")

                navigation = self.page.get_by_role("navigation", name="Primary")
                for group in ("Study", "Operations", "Admin"):
                    expect(
                        navigation.locator(".nav-group-label", has_text=group)
                    ).to_be_visible()
                expect(
                    self.page.locator('aside[aria-label="Active context"]')
                ).to_be_visible()
                table_region = self.page.get_by_role("region", name="Study targets")
                expect(table_region).to_be_visible()

                layout = self.page.evaluate(
                    """() => ({
                        documentWidth: document.documentElement.scrollWidth,
                        viewportWidth: document.documentElement.clientWidth,
                        blocks: [...document.querySelectorAll(
                            '.topbar, .acting-user-banner, .context-bar, main'
                        )].map((element) => {
                            const rect = element.getBoundingClientRect();
                            return {top: rect.top, bottom: rect.bottom};
                        }),
                    })"""
                )
                self.assertLessEqual(layout["documentWidth"], layout["viewportWidth"])
                for previous, current in zip(
                    layout["blocks"],
                    layout["blocks"][1:],
                    strict=False,
                ):
                    self.assertLessEqual(previous["bottom"], current["top"] + 1)

                region_bounds = table_region.bounding_box()
                self.assertIsNotNone(region_bounds)
                self.assertGreaterEqual(region_bounds["x"], 0)
                self.assertLessEqual(
                    region_bounds["x"] + region_bounds["width"],
                    viewport["width"] + 1,
                )
                screenshot = self._capture_screenshot(
                    f"profiles-{viewport['width']}x{viewport['height']}.png"
                )
                self.assertGreater(len(screenshot), 1_000)

    def test_japanese_profile_creation_and_selection(self) -> None:
        seed_registered_account(
            self.identities,
            self.accounts,
            load_bot_config(),
            discord_user_id=self.web_user_id,
            display_label="E2E Target User",
            registration_payload={
                "hostNum": 1,
                "syncKey": "e2e-target-create",
            },
        )
        self.page.goto(f"{self.base_url}/profiles")

        self.page.get_by_label("Name").fill("E2E Japanese")
        self.page.get_by_label("Language").select_option("japanese")
        self.page.get_by_label("Anki runtime").select_option("primary")
        self.page.get_by_label("Write deck").fill("Japanese::E2E")
        self.page.get_by_label("Note type").fill("Japanese JSON Vocab")
        self.page.get_by_label("Target ID").fill("e2e-japanese")
        self.page.get_by_role("button", name="Save Target").click()

        expect(self.page).to_have_url(re.compile(r"/profiles"))
        expect(self.page.get_by_text("Study target saved")).to_be_visible()
        japanese_row = self.page.locator("tr", has_text="E2E Japanese")
        expect(japanese_row).to_contain_text("Japanese::E2E")
        expect(japanese_row).to_contain_text("Japanese JSON Vocab")
        expect(japanese_row).to_contain_text("Yes")

        self.page.locator("tr", has_text="Default Chinese").get_by_role("button", name="Select").click()
        expect(self.page.locator("tr", has_text="Default Chinese")).to_contain_text("Yes")
        self.page.locator("tr", has_text="E2E Japanese").get_by_role("button", name="Select").click()
        expect(self.page.locator("tr", has_text="E2E Japanese")).to_contain_text("Yes")

    def test_registration_finish_creates_japanese_profile_and_queue(self) -> None:
        self.page.goto(f"{self.base_url}/admin/anki-registration")

        self._start_registration()
        expect(self.page.locator("#registration-vnc-screen")).to_be_visible()
        expect(self.page.locator("#registration-vnc-screen")).to_have_attribute(
            "data-vnc-timeout-seconds",
            re.compile(r"^[1-9][0-9]*$"),
        )

        self.page.get_by_label("Target name").fill("E2E Registered Japanese")
        self.page.get_by_label("Language").select_option("japanese")
        self.page.get_by_label("Write deck").fill("Japanese::Registered E2E")
        self.page.get_by_label("Note type").fill("Japanese JSON Vocab")
        self.page.get_by_label("Target ID").fill("e2e-registered-ja")
        self.page.get_by_role("button", name="Connect Anki Account").click()

        expect(self.page).to_have_url(re.compile(r"/profiles"))
        expect(self.page.get_by_text("Preparing your Anki account in an isolated profile.", exact=False)).to_be_visible()
        registered_row = self.page.locator("tr", has_text="e2e-registered-ja")
        expect(registered_row).to_contain_text("E2E Registered Japanese")
        expect(registered_row).to_contain_text("Japanese::Registered E2E")

        self.page.goto(f"{self.base_url}/admin/sync-queue")
        queued_row = self.page.locator("tr", has_text="pending")
        expect(queued_row).to_be_visible()
        expect(queued_row.get_by_role("cell").nth(3)).to_have_text("2")

    def test_account_reconnect_selects_replacement_and_explains_retained_data(self) -> None:
        seed_registered_account(
            self.identities,
            self.accounts,
            load_bot_config(),
            discord_user_id=self.web_user_id,
            display_label="Previous account",
            registration_payload={"syncKey": "previous-account-key"},
        )
        self.page.goto(f"{self.base_url}/admin/anki-registration")
        self._start_registration()
        self.page.get_by_label("Target name").fill("Replacement Chinese")
        self.page.get_by_label("Language").select_option("chinese")
        self.page.get_by_role("button", name="Connect Anki Account").click()

        expect(self.page).to_have_url(re.compile(r"/profiles"))
        selected = self.profiles.selected_profile_for_user(self.web_user_id)
        self.assertIsNotNone(selected)
        self.assertNotEqual(selected.profile_id, "e2e-owned-chinese")
        expect(self.page.locator("tr", has_text=selected.profile_id)).to_contain_text(
            "Replacement Chinese"
        )
        expect(self.page.locator("tr", has_text="e2e-owned-chinese")).to_have_count(0)
        self.assertIn(
            selected.profile_id,
            {cookie["value"] for cookie in self.context.cookies()},
        )
        self.page.goto(f"{self.base_url}/admin/anki-registration")
        expect(self.page.get_by_text("Previous account data is kept separately", exact=False)).to_be_visible()
        expect(self.page.get_by_role("status").filter(
            has_text="Preparing your Anki account"
        )).to_be_visible()

    def test_mobile_vnc_keyboard_forwards_text_and_control_keys(self) -> None:
        vnc = patch(
            "anki_builder_app.interfaces.vnc_proxy.open_vnc_connection",
            new=AsyncMock(side_effect=OSError("synthetic desktop unavailable")),
        )
        vnc.start()
        self.addCleanup(vnc.stop)
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.goto(f"{self.base_url}/admin/anki-registration")
        self._start_registration()

        vnc_screen = self.page.locator("#registration-vnc-screen")
        expect(vnc_screen).to_be_visible()
        disconnected_toggle = self.page.get_by_role("button", name="Open keyboard")
        expect(disconnected_toggle).to_be_visible()
        expect(disconnected_toggle).to_be_disabled()
        registration_layout = self.page.evaluate(
            """() => {
                const keyboard = document.querySelector('.vnc-keyboard');
                const screen = document.querySelector('#registration-vnc-screen');
                const keyboardBounds = keyboard.getBoundingClientRect();
                const screenBounds = screen.getBoundingClientRect();
                return {
                    keyboardBottom: keyboardBounds.bottom,
                    screenTop: screenBounds.top,
                };
            }"""
        )
        self.assertLessEqual(
            registration_layout["keyboardBottom"],
            registration_layout["screenTop"],
        )

        result = self.page.evaluate(
            """async () => {
                const {mountVncKeyboard} = await import('/static/vnc_keyboard.js');
                const host = document.createElement('div');
                host.id = 'test-vnc-screen';
                host.className = 'vnc-screen';
                document.querySelector('main').append(host);
                const sent = [];
                const keyboard = mountVncKeyboard(
                    host,
                    (keysym, code) => sent.push({keysym, code}),
                );
                keyboard.setConnected(true);
                const consoleElement = host.closest('.vnc-console');
                const toggle = consoleElement.querySelector('.vnc-keyboard-toggle');
                toggle.click();
                const input = consoleElement.querySelector('.vnc-keyboard-input input');
                input.value = 'A猫';
                input.dispatchEvent(new InputEvent('input', {bubbles: true}));
                input.dispatchEvent(new CompositionEvent('compositionstart', {
                    bubbles: true,
                }));
                input.value = 'あ';
                input.dispatchEvent(new InputEvent('input', {
                    bubbles: true,
                    isComposing: true,
                }));
                const sentDuringComposition = sent.length;
                input.dispatchEvent(new CompositionEvent('compositionend', {
                    bubbles: true,
                    data: 'あ',
                }));
                consoleElement.querySelector('[data-code="Tab"]').click();
                input.dispatchEvent(new InputEvent('beforeinput', {
                    bubbles: true,
                    cancelable: true,
                    inputType: 'deleteContentBackward',
                }));
                input.dispatchEvent(new KeyboardEvent('keydown', {
                    bubbles: true,
                    cancelable: true,
                    code: 'Enter',
                    key: 'Enter',
                }));
                return {
                    sent,
                    sentDuringComposition,
                    retainedValue: input.value,
                    expanded: toggle.getAttribute('aria-expanded'),
                    documentWidth: document.documentElement.scrollWidth,
                    viewportWidth: document.documentElement.clientWidth,
                };
            }"""
        )

        self.assertEqual(
            result["sent"],
            [
                {"keysym": ord("A"), "code": ""},
                {"keysym": 0x01000000 | ord("猫"), "code": ""},
                {"keysym": 0x01000000 | ord("あ"), "code": ""},
                {"keysym": 0xFF09, "code": "Tab"},
                {"keysym": 0xFF08, "code": "Backspace"},
                {"keysym": 0xFF0D, "code": "Enter"},
            ],
        )
        self.assertEqual(result["sentDuringComposition"], 2)
        self.assertEqual(result["retainedValue"], "")
        self.assertEqual(result["expanded"], "true")
        self.assertLessEqual(result["documentWidth"], result["viewportWidth"])
        self.assertGreater(
            len(self._capture_screenshot("vnc-keyboard-mobile.png")),
            1_000,
        )

    def test_acting_user_context_and_missing_account_sync_state(self) -> None:
        self.page.goto(f"{self.base_url}/admin/users")
        create_form = self.page.locator('form[action="/admin/users"]')
        create_form.get_by_label("User ID").fill("12345")
        create_form.get_by_label("Name").fill("E2E Acting User")
        create_form.get_by_role("button", name="Add User").click()

        expect(self.page.get_by_text("User 12345 saved")).to_be_visible()
        acting_form = self.page.locator('form[action="/admin/acting-user"]')
        acting_form.get_by_label("Act as").select_option("12345")
        acting_form.get_by_role("button", name="Select user").click()

        expect(self.page.get_by_text("Acting user updated")).to_be_visible()
        expect(self.page.locator(".acting-user-banner")).to_contain_text(
            "E2E Acting User (12345)"
        )
        expect(
            self.page.locator('aside[aria-label="Active context"]')
        ).to_contain_text("12345")

        self.page.goto(f"{self.base_url}/status")
        self.page.get_by_role("button", name="Queue Anki Sync").click()
        expect(self.page.get_by_role("alert")).to_contain_text(
            "AnkiWeb registration is required before syncing."
        )

    def test_admin_deletes_another_users_target_with_exact_confirmation(
        self,
    ) -> None:
        managed_user_id = 120000000000000005
        profile = StudyProfile(
            profile_id="e2e-managed-japanese",
            display_name="Managed Japanese",
            anki_runtime_id="primary",
            deck_name="Japanese::Managed",
            model_name="Japanese JSON Vocab",
            source_language="en",
            target_language="ja",
            language_pack_id="japanese",
            card_template_id="japanese-vocab-v1",
            owner_user_id=managed_user_id,
        )
        self.profiles.upsert_profile(profile)
        seed_registered_account(
            self.identities,
            self.accounts,
            load_bot_config(),
            discord_user_id=managed_user_id,
            display_label="Managed Target Owner",
            registration_payload={"syncKey": "e2e-managed-delete"},
        )
        self.profiles.select_profile_for_user(
            managed_user_id,
            profile.profile_id,
        )
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.goto(f"{self.base_url}/admin/users")

        target_summary = self.page.locator(
            ".profile-summary",
            has_text=profile.profile_id,
        )
        layout = self.page.evaluate(
            """() => ({
                documentWidth: document.documentElement.scrollWidth,
                viewportWidth: document.documentElement.clientWidth,
            })"""
        )
        self.assertLessEqual(layout["documentWidth"], layout["viewportWidth"])
        self.assertGreater(
            len(self._capture_screenshot("admin-target-delete-mobile.png")),
            1_000,
        )
        target_summary.get_by_label("Delete target confirmation").fill(
            profile.profile_id
        )
        target_summary.get_by_role("button", name="Delete Target").click()

        expect(self.page.get_by_text(f"Deleted target {profile.profile_id}")).to_be_visible()
        expect(self.page.get_by_text("Anki deck Japanese::Managed")).to_be_visible()
        self.assertIsNone(self.profiles.profile_by_id(profile.profile_id))
        self.assertIsNotNone(
            self.identities.user_for_identity(
                "discord",
                str(managed_user_id),
            )
        )

    def test_required_translation_message_reports_native_validation(self) -> None:
        self.page.goto(f"{self.base_url}/translate")

        self.page.get_by_role("button", name="Send").click()

        message = self.page.get_by_label("Message")
        expect(message).to_be_focused()
        self.assertFalse(message.evaluate("element => element.checkValidity()"))
        self.assertGreater(
            len(self._capture_screenshot("translation-validation.png")),
            1_000,
        )

    def test_japanese_spelling_confirmation_appends_once_and_restores_enabled_controls(self):
        profile = self.profiles.profile_by_id("e2e-owned-chinese")
        self.profiles.upsert_profile(replace(
            profile, profile_id="e2e-owned-japanese", display_name="Owned Japanese",
            language_pack_id="japanese", card_template_id="japanese-vocab-v1",
            target_language="ja", model_name="Japanese JSON Vocab",
        ))
        started, finish = threading.Event(), threading.Event()
        def translate(text, target_lang, *, source_lang=None):
            if text == "小説家":
                started.set()
                if not finish.wait(10):
                    raise AssertionError("test did not release correction")
            return "novelist"
        with patch.object(DeepLTranslator, "translate", side_effect=translate) as provider:
            self.page.goto(f"{self.base_url}/translate")
            self.page.select_option('#translator-language', 'ja')
            self.page.get_by_label("Message").fill("小说家")
            self.page.get_by_role("button", name="Send", exact=True).click()
            expect(self.page.get_by_role("button", name="Use 小説家", exact=True)).to_be_visible()
            expect(self.page.locator('.translator-reading-guidance')).to_contain_text("Reading unavailable for: 说家.")
            provider.assert_called_once_with("小说家", "en-US", source_lang="JA")
            correction = self.page.locator('form[action="/translate/correct"]')
            try:
                pending = correction.evaluate("""form => {
                    const button = form.querySelector('button');
                    button.click();
                    return {disabled: button.disabled,
                        duplicateAllowed: form.dispatchEvent(new Event('submit', {cancelable:true, bubbles:true}))};
                }""")
                self.assertTrue(started.wait(5))
                self.assertEqual(pending, {"disabled": True, "duplicateAllowed": False})
            finally:
                finish.set()
            expect(self.page.locator('[data-translator-turn]')).to_have_count(2)
            expect(self.page.locator('.translator-reading').last).to_contain_text("小説家（しょうせつか · shousetsuka）")
            expect(self.page.locator('form[action="/translate/add"] textarea').first).to_have_value("小说家")
            expect(self.page.locator('form[action="/translate/add"] textarea').last).to_have_value("小説家")
            self.assertEqual(provider.call_count, 2)
            self.page.reload()
            expect(self.page.get_by_role("button", name="Use 小説家", exact=True)).to_be_enabled()
            expect(self.page.locator('[data-translator-turn]')).to_have_count(2)

    def test_translator_restores_only_current_context_without_persisting_tokens(self):
        profile = self.profiles.profile_by_id("e2e-owned-chinese")
        self.profiles.upsert_profile(replace(
            profile, profile_id="e2e-owned-japanese", display_name="Owned Japanese",
            language_pack_id="japanese", card_template_id="japanese-vocab-v1",
            target_language="ja", model_name="Japanese JSON Vocab",
        ))
        self.page.goto(f"{self.base_url}/translate")
        self.page.evaluate("""() => {
            sessionStorage.setItem('anki_builder.translator.language.v2', 'ja');
            sessionStorage.setItem('anki_builder.translator.thread.v2', '<p>legacy transcript</p>');
        }""")
        self.page.reload()
        expect(self.page.locator('#translator-language')).to_have_value("zh")
        expect(self.page.locator('#translator-thread')).to_be_empty()
        self.page.select_option('#translator-language', 'ja')
        result = TranslationResult(
            source_language=language_info('en'),
            target_language=language_info('ja'),
            study_language=language_info("ja"),
            translated_text="test translation",
            source_text_for_anki="test translation",
            reading=TranslationReading("test translation", "test reading"),
        )
        with patch.object(TranslationWorkflow, "translate_message", return_value=result) as translate:
            self.page.get_by_label("Message").fill("hello")
            self.page.get_by_role("button", name="Send", exact=True).click()
            expect(self.page.get_by_role("button", name="Add to Anki")).to_be_visible()
            translate.assert_called_once_with("hello", "ja")
        token = self.page.locator('#translator-form input[name="_csrf_token"]').input_value()
        stored = self.page.evaluate("sessionStorage.getItem('anki_builder.translator.thread.v3')")
        self.assertNotIn(token, stored)
        self.page.reload()
        expect(self.page.locator('#translator-language')).to_have_value("zh")
        expect(self.page.get_by_role("button", name="Add to Anki")).to_be_visible()
        self.assertEqual(
            self.page.locator('#translator-thread input[name="_csrf_token"]').first.input_value(), token,
        )
        # The restored form must pass the real CSRF dependency. Empty input is
        # rejected by the route before any Anki operation, after CSRF succeeds.
        self.page.locator('#translator-thread textarea[name="source_text_for_anki"]').first.evaluate(
            "element => element.value = ' '"
        )
        with self.page.expect_response(lambda response: response.url.endswith('/translate/add')) as response:
            self.page.get_by_role("button", name="Add to Anki").click()
        self.assertEqual(response.value.status, 400)
        expect(self.page.get_by_text("No translated text is available to add.")).to_be_visible()
        self.page.goto(f"{self.base_url}/profiles")
        self.page.locator('tr', has_text='Owned Japanese').get_by_role('button', name='Select', exact=True).click()
        self.page.goto(f"{self.base_url}/translate")
        expect(self.page.locator('#translator-language')).to_have_value("ja")
        expect(self.page.locator('#translator-thread')).to_be_empty()
        self.identities.ensure_user_for_identity("discord", "8", "Second browser user")
        self.page.goto(f"{self.base_url}/admin/users")
        self.page.select_option('select[name="user_id"]', "8")
        self.page.get_by_role("button", name="Select user").click()
        self.page.goto(f"{self.base_url}/translate")
        expect(self.page.locator('#translator-thread')).to_be_empty()
        self.assertNotEqual(
            self.page.locator('#translator-form input[name="_csrf_token"]').input_value(), token,
        )

    def test_browse_filter_sort_pagination_and_layout_at_desktop_and_mobile(self) -> None:
        seed_registered_account(
            self.identities,
            self.accounts,
            load_bot_config(),
            discord_user_id=self.web_user_id,
            display_label="E2E Browse User",
            registration_payload={"hostNum": 1, "syncKey": "e2e-browse"},
        )
        original_invoke = FakeAnkiConnectClient.invoke

        def browse_invoke(self, action, params=None, **kwargs):
            payload = dict(params or {})
            if action == "deckNames":
                return ["Chinese"]
            if action == "getDeckStats":
                return {
                    "1": {
                        "name": "Chinese",
                        "new_count": 10,
                        "learn_count": 5,
                        "review_count": 15,
                        "total_in_deck": 30,
                    }
                }
            if action == "findNotes":
                query = str(payload.get("query", ""))
                match = re.search(r"nid:(\d+)", query)
                return [int(match.group(1))] if match else list(range(1, 31))
            if action == "notesInfo":
                return [_browse_note_info(int(note_id)) for note_id in payload.get("notes", [])]
            return original_invoke(self, action, params, **kwargs)

        with patch.object(FakeAnkiConnectClient, "invoke", browse_invoke):
            for viewport in (
                {"width": 1440, "height": 900},
                {"width": 390, "height": 844},
            ):
                with self.subTest(viewport=viewport):
                    self.page.set_viewport_size(viewport)
                    self.page.goto(f"{self.base_url}/browse?deck=Chinese&page_size=10")
                    expect(self.page.get_by_text("Showing 1-10 of 30 notes")).to_be_visible()
                    expect(self.page.get_by_text("Page 1 of 3")).to_be_visible()

                    self.page.get_by_label("Search notes").fill("Term 1")
                    self.page.get_by_label("Sort").select_option("label-asc")
                    self.page.get_by_role("button", name="Apply").click()

                    expect(self.page.get_by_text("Showing 1-10 of 11 notes")).to_be_visible()
                    expect(self.page.get_by_text("Page 1 of 2")).to_be_visible()
                    edit_link = self.page.get_by_role("link", name="Edit").first
                    expect(edit_link).to_have_attribute("href", re.compile(r"deck=Chinese"))
                    expect(edit_link).to_have_attribute("href", re.compile(r"study_target="))

                    layout = self.page.evaluate(
                        """() => ({
                            documentWidth: document.documentElement.scrollWidth,
                            viewportWidth: document.documentElement.clientWidth,
                            tableWidths: [...document.querySelectorAll('.table-scroll')].map(
                                (element) => ({
                                    width: element.getBoundingClientRect().width,
                                    parentWidth: element.parentElement.getBoundingClientRect().width,
                                })
                            ),
                        })"""
                    )
                    self.assertLessEqual(layout["documentWidth"], layout["viewportWidth"])
                    for bounds in layout["tableWidths"]:
                        self.assertLessEqual(bounds["width"], bounds["parentWidth"] + 1)
                    self.assertGreater(
                        len(
                            self._capture_screenshot(
                                f"browse-{viewport['width']}x{viewport['height']}.png"
                            )
                        ),
                        1_000,
                    )

    def _capture_screenshot(self, filename: str) -> bytes:
        screenshot = self.page.screenshot(full_page=True)
        output_dir = os.environ.get("ANKI_BUILDER_E2E_SCREENSHOT_DIR", "").strip()
        if output_dir:
            destination = Path(output_dir)
            destination.mkdir(parents=True, exist_ok=True)
            (destination / filename).write_bytes(screenshot)
        return screenshot

    def _start_registration(self) -> None:
        self.page.get_by_role("button", name="Start VNC Registration").click()
        accept = self.page.get_by_role(
            "button",
            name="Accept Turn and Start VNC",
        )
        expect(accept).to_be_visible()
        accept.click()
        expect(
            self.page.get_by_text("Registration session started")
        ).to_be_visible()

def _browse_note_info(note_id: int) -> dict:
    values = {
        "NoteKey": f"key-{note_id}",
        "Traditional": f"Term {note_id}",
        "Simplified": f"Term {note_id}",
        "Pinyin": f"reading {note_id}",
        "POS": "Noun",
        "Definition": f"Definition {note_id}",
        "ExampleFrag": f"Example {note_id}",
        "Audio": "",
        "SentenceAudio": "",
    }
    return {
        "noteId": note_id,
        "fields": {name: {"value": value} for name, value in values.items()},
    }


def _browser_unavailable(message: str) -> None:
    required = os.environ.get("ANKI_BUILDER_REQUIRE_BROWSER_E2E", "").strip().lower()
    if required in {"1", "true", "yes", "on"}:
        raise AssertionError(message)
    raise unittest.SkipTest(message)


if __name__ == "__main__":
    unittest.main()
