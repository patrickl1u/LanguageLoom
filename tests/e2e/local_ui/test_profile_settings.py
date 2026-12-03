"""Profile settings UX uses canonical persistence and rejects stale drafts."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import importlib.util

from playwright.sync_api import expect, sync_playwright

from anki_builder_app.composition.local_ui import demo_settings
from anki_builder_app.study_profiles.models import StudyProfileContext
from tests.helpers.web_server import RunningWebServer


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class ProfileSettingsBrowserTests(unittest.TestCase):
    def test_save_reload_and_discord_conflict(self):
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        with sync_playwright() as pw:
            for engine, width in [('chromium', 1440), ('chromium', 390), ('webkit', 390)]:
                with self.subTest(engine=engine, width=width), TemporaryDirectory() as directory:
                    path = Path(directory)
                    binding = demo_settings(path)
                    context = StudyProfileContext(user_id=1, profile_id='local-demo-chinese')
                    browser = getattr(pw, engine).launch()
                    try:
                        with RunningWebServer(create_app(LocalCollection(path), profile_settings=binding)) as server:
                            page = browser.new_page(viewport={'width': width, 'height': 900})
                            errors = []
                            page.on('pageerror', lambda error, errors=errors: errors.append(str(error)))
                            page.goto(server.base_url)
                            page.get_by_role('button', name='Settings', exact=True).click()
                            expect(page.get_by_role('combobox', name='Chinese voice', exact=True)).to_be_enabled()
                            page.get_by_role('combobox', name='Chinese voice', exact=True).select_option('zh-edge-yunxi')
                            page.get_by_role('combobox', name='Example difficulty', exact=True).select_option('advanced')
                            page.get_by_role('combobox', name='Chinese display', exact=True).select_option('traditional')
                            page.get_by_role('button', name='Browse', exact=True).click()
                            page.get_by_role("dialog", name="Discard profile changes?").get_by_role("button", name="Cancel").click()
                            expect(page.locator('#settings-view')).to_be_visible()
                            page.get_by_role('button', name='Save profile settings', exact=True).click()
                            expect(page.locator('[data-profile-notice]')).to_contain_text('Profile settings saved')
                            saved = binding.service.for_owner(context)[1]
                            self.assertEqual((saved.voice_id, saved.example_difficulty, saved.chinese_display),
                                             ('zh-edge-yunxi', 'advanced', 'traditional'))
                            page.reload()
                            page.get_by_role('button', name='Settings', exact=True).click()
                            expect(page.get_by_role('combobox', name='Chinese display', exact=True)).to_have_value('traditional')
                            page.get_by_role('combobox', name='Chinese display', exact=True).select_option('both')
                            # Simulate a concurrent Discord save through its real application service.
                            binding.service.save(context, expected=saved, voice_id=saved.voice_id,
                                                 example_difficulty='beginner', chinese_display='simplified')
                            page.get_by_role('button', name='Save profile settings', exact=True).click()
                            expect(page.locator('[data-profile-notice]')).to_contain_text('Settings changed in another panel')
                            expect(page.get_by_role('combobox', name='Chinese display', exact=True)).to_have_value('simplified')
                            expect(page.get_by_role('button', name='Save profile settings', exact=True)).to_be_disabled()
                            self.assertEqual(binding.service.for_owner(context)[1].chinese_display, 'simplified')
                            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                            self.assertEqual(errors, [])
                            page.screenshot(path=path / "profile-settings.png", full_page=True)
                    finally:
                        browser.close()
